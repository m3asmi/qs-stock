# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Bon de livraison cible : champs documentaires et double lecture.

INV-133 — le BL exprime les quantités en palettes **et** en cartons ; une
seule des deux unités est une information incomplète (double lecture palette/carton).
`wms.pallet` reste la seule source de l'unité logistique (contrainte
transverse de la phase 8) : ce module ne recalcule aucun état de palette, il
lit seulement les cartons que le picking courant a fait sortir de chaque
colis-palette.

INV-134 — l'immatriculation du véhicule, le nom du chauffeur, la température
relevée et le champ libre sont saisissables tant que le picking n'est pas
validé, puis figés. Un attribut `readonly` de vue ne protège pas d'un appel
RPC direct ; la garde vit donc sur `write()`.
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

# Champs documentaires du BL, figés par INV-134 une fois le picking `done`.
# `wms_carrier_name` les rejoint avec le bordereau transporteur : il
# relève de la même nature — une mention portée sur un document remis au
# transporteur, qui ne doit jamais diverger de l'enregistrement après coup.
WMS_BL_DOC_FIELDS = (
    "wms_vehicle_plate",
    "wms_driver_name",
    "wms_temperature",
    "wms_free_text",
    "wms_carrier_name",
)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    wms_vehicle_plate = fields.Char(
        string="Immatriculation véhicule",
        copy=False,
        help="Immatriculation du véhicule qui emporte la marchandise.",
    )
    wms_driver_name = fields.Char(
        string="Nom du chauffeur",
        copy=False,
        help="Chauffeur qui prend en charge la marchandise au chargement.",
    )
    wms_temperature = fields.Float(
        string="Température relevée",
        copy=False,
        help="Valeur unique relevée par l'opérateur au chargement — pas une "
        "mesure de sonde automatique, et jamais obligatoire.",
    )
    wms_free_text = fields.Text(
        string="Champ libre",
        copy=False,
        help="Précision libre (ex. chambre d'origine en cas de chargement "
        "multi-chambres).",
    )
    wms_carrier_name = fields.Char(
        string="Transporteur",
        copy=False,
        help="Société de transport qui prend la marchandise en charge. Saisie "
        "libre : ce dépôt ne déclare aucun référentiel transporteur, et "
        "l'installer entraînerait l'application Ventes dans un WMS qui n'en "
        "a pas l'usage.",
    )

    def button_validate(self):
        self._wms_check_outgoing_transport()
        return super().button_validate()

    def _action_done(self):
        # The batch and scan actions use button_validate. Keep this backstop
        # for server-side callers that finalize a picking directly.
        self._wms_check_outgoing_transport()
        return super()._action_done()

    def _wms_check_outgoing_transport(self):
        """Apply the policy of each picking's company before dispatch."""
        for picking in self:
            if (
                picking.state in ("done", "cancel")
                or picking.picking_type_id.code != "outgoing"
                or not picking.company_id.wms_require_outgoing_transport
            ):
                continue
            carrier = (picking.wms_carrier_name or "").strip()
            plate = (picking.wms_vehicle_plate or "").strip()
            if not carrier and not plate:
                raise UserError(
                    _(
                        "Carrier and vehicle plate are required before "
                        "validating an outgoing transfer."
                    )
                )
            if not carrier:
                raise UserError(
                    _("Carrier is required before validating an outgoing transfer.")
                )
            if not plate:
                raise UserError(
                    _("Vehicle plate is required before validating an outgoing transfer.")
                )
        return True

    def write(self, vals):
        """INV-134 : refuser toute modification des champs documentaires du BL
        une fois le picking validé.

        La garde porte sur l'état déjà enregistré de chaque picking, avant
        cette écriture — jamais sur `vals` — pour ne pas bloquer la dernière
        saisie faite au moment même de la validation (la règle les rend
        saisissables « jusqu'à » la validation, pas avant elle).
        """
        if any(field_name in vals for field_name in WMS_BL_DOC_FIELDS):
            frozen = self.filtered(lambda picking: picking.state == "done")
            if frozen:
                raise UserError(
                    _(
                        "Les champs documentaires du bon de livraison et du "
                        "bordereau transporteur (transporteur, "
                        "immatriculation, chauffeur, température, champ "
                        "libre) sont figés une fois le picking "
                        "%(pickings)s validé : un document imprimé ne doit "
                        "jamais diverger de son enregistrement.",
                        pickings=", ".join(frozen.mapped("name")),
                    )
                )
        return super().write(vals)

    # ── INV-133 : double lecture palette et carton ────────────────────

    def _wms_pallet_lines(self):
        """Cartons que ce picking a fait sortir de chaque palette source.

        Le colis source d'une ligne de mouvement (`stock.move.line.package_id`)
        est le colis d'où partent les cartons, quel que soit son sort à
        l'arrivée (colis intact déplacé en bloc, ou détaché en cartons
        épars) : c'est donc lui, et lui seul, qui sert à retrouver la
        palette. Une palette dont aucune ligne de ce picking ne cite le colis
        n'a pas sa place sur ce BL.
        """
        self.ensure_one()
        if "wms.pallet" not in self.env:
            return []
        package_ids = self.move_line_ids.package_id.ids
        if not package_ids:
            return []
        pallets = self.env["wms.pallet"].search([("package_id", "in", package_ids)])
        lines = []
        for pallet in pallets:
            moved_qty = sum(
                self.move_line_ids.filtered(
                    lambda ml, pkg=pallet.package_id: ml.package_id == pkg
                ).mapped("quantity")
            )
            if not moved_qty:
                continue
            carton_qty = int(round(moved_qty))
            lines.append(
                {
                    "pallet": pallet,
                    "carton_qty": carton_qty,
                    # Entamée au sens de CE BL : ce document ne fait sortir
                    # qu'une partie de la capacité de la palette, pas son
                    # état courant après coup (une palette vidée par une
                    # sortie complète n'est plus « is_open », cf. INV-007).
                    "is_open": carton_qty < pallet.carton_qty,
                }
            )
        return lines

    def _wms_pallet_totals(self):
        """(nombre de palettes, total de cartons) pour le bandeau du BL."""
        lines = self._wms_pallet_lines()
        return len(lines), sum(line["carton_qty"] for line in lines)

    def _wms_shipment_weight(self):
        """Poids de l'expédition pour le bordereau transporteur.

        Source de premier rang : le poids déclaré des palettes que ce picking
        fait réellement sortir (`wms.pallet.weight`).

        ``value`` est la somme des poids **connus**, et rien d'autre : une
        palette non pesée ne s'invente pas un poids, mais elle ne disparaît
        pas non plus du compte. C'est pourquoi ``missing`` l'accompagne
        toujours, et pourquoi le bordereau n'imprime jamais ``value`` sous le
        titre « poids total » quand ``complete`` est faux — un total
        sous-estimé, signé par le transporteur, vaut moins que pas de total.

        Repli quand ce picking ne sort aucune palette : les poids natifs
        d'Odoo, poids d'expédition puis poids en vrac.

        :return: dict ``value`` (kg, somme des poids connus), ``unit_count``
            (palettes sur le bordereau), ``weighed`` (palettes pesées),
            ``missing`` (palettes sans poids), ``complete``, ``source``.
        """
        self.ensure_one()
        lines = self._wms_pallet_lines()
        if lines:
            weights = [line["pallet"].weight for line in lines]
            missing = sum(1 for weight in weights if not weight)
            return {
                "value": sum(weights),
                "unit_count": len(weights),
                "weighed": len(weights) - missing,
                "missing": missing,
                "complete": not missing,
                "source": "pallet",
            }
        native = self.shipping_weight or self.weight_bulk
        return {
            "value": native,
            "unit_count": 0,
            "weighed": 1 if native else 0,
            "missing": 0 if native else 1,
            "complete": bool(native),
            "source": "native",
        }

    # ── Les trois parties du bon de livraison ─────────────────────────
    #
    # Un entrepôt 3PL fait intervenir trois rôles que le document doit tenir
    # distincts, comme le font les progiciels de référence : SAP sépare la
    # fonction partenaire `SH`/`WE` (ship-to, destinataire physique) de la
    # propriété du stock, qu'il porte sur le quant (`Owner` et
    # `Party entitled to dispose`), le dépositaire étant encore un troisième
    # rôle. Odoo porte la même distinction : `stock.move.partner_id` est
    # l'« adresse de destination », tandis qu'`owner_id` sur la ligne de
    # mouvement est le propriétaire dont sort la marchandise.
    #
    # Imprimer deux fois le même partenaire sous deux libellés ne dit rien au
    # client : ce qu'il attend du BL, c'est la preuve d'un mouvement de SON
    # stock vers un destinataire nommé.

    def _wms_goods_owner(self):
        """Propriétaire(s) de la marchandise sortie par ce picking.

        Lu sur `wms.pallet.owner_id` des palettes réellement expédiées, avec
        repli sur `picking.owner_id or picking.partner_id`.

        Ce n'est PAS `move_line_ids.owner_id`. Ce champ est la consignation
        native d'Odoo, une notion distincte que ce dépôt ne synchronise
        jamais avec la palette : la ségrégation client est portée par
        `wms.pallet.owner_id` (voir la docstring de
        `wms_picking_strategy.stock_move._wms_reserve_pallets`, qui l'énonce
        et s'y tient pour la réservation FEFO). Lire la consignation ici
        renverrait un recordset vide sur toute donnée réelle, et le bloc
        « Client (Propriétaire) » retomberait silencieusement sur le contact
        du picking — en affichant un contact sous le libellé « propriétaire ».

        Le repli reprend la résolution de
        `wms_picking_strategy._wms_expected_owner`, elle-même alignée sur
        `stock_owner_restriction`, pour qu'un même picking ne désigne pas
        deux clients différents selon qu'on le réserve ou qu'on l'imprime.

        Renvoie un recordset : un picking multi-propriétaires reste
        imprimable et le signale, plutôt que d'être refusé (le BL livre un
        document, il n'ajoute aucun blocage).
        """
        self.ensure_one()
        if "wms.pallet" in self.env:
            packages = self.move_line_ids.package_id | self.move_line_ids.result_package_id
            if packages:
                owners = (
                    self.env["wms.pallet"]
                    .search([("package_id", "in", packages.ids)])
                    .owner_id
                )
                if owners:
                    return owners
        return self.owner_id or self.partner_id

    def _wms_delivery_address(self):
        """Destinataire physique de la livraison.

        `stock.move.partner_id` est l'« adresse de destination » d'Odoo et
        prime quand elle est renseignée ; `picking.partner_id`, dont le
        libellé natif est seulement « Contact », sert de repli.
        """
        self.ensure_one()
        return self.move_ids[:1].partner_id or self.partner_id

    def _wms_move_first_lines(self):
        """Première ligne de chaque mouvement, dans l'ordre des lignes du BL.

        Un mouvement servi par plusieurs palettes a une ligne par palette ;
        sa quantité demandée, qui est celle du mouvement, ne s'imprime que sur
        la première : répétée, elle se lirait comme une demande multipliée.
        Une ligne sans mouvement reste sa propre première ligne.
        """
        self.ensure_one()
        first_lines = self.env["stock.move.line"]
        seen_moves = self.env["stock.move"]
        for move_line in self.move_line_ids:
            if move_line.move_id and move_line.move_id in seen_moves:
                continue
            seen_moves |= move_line.move_id
            first_lines |= move_line
        return first_lines

    @api.model
    def _wms_lot_expiry(self, lot, package=None):
        """DLC d'un lot pour une ligne du BL.

        Source unique : `wms.pallet.lot`, qui porte déjà le « DLC à
        compléter » par lot (wms_pallet/models/wms_pallet_lot.py). On ne lit
        jamais `stock.lot.expiration_date` ici : ce champ dépend du module
        `product_expiry`, une dépendance que ce module n'a pas, et le lire
        créerait un second mécanisme concurrent pour la même donnée.

        La lecture est bornée à la palette d'où sortent ces cartons.
        `wms.pallet.lot` ne porte aucune contrainte d'unicité sur `lot_id` —
        seule la cohérence produit est contrainte — donc un même lot de
        production réparti sur plusieurs palettes, cas normal en 3PL, peut
        exister avec des DLC différentes. Chercher le lot globalement ferait
        imprimer la date d'une autre palette sans rien signaler, sur un
        document qui se veut opposable.

        Sans palette identifiable, on retient la DLC la plus proche plutôt
        qu'une ligne arbitraire : sur une denrée, la date la plus courte est
        la seule approximation sûre.
        """
        if not lot or "wms.pallet.lot" not in self.env:
            return False
        domain = [("lot_id", "=", lot.id), ("expiry_date", "!=", False)]
        if package:
            domain.append(("pallet_id.package_id", "=", package.id))
        line = self.env["wms.pallet.lot"].search(
            domain, limit=1, order="expiry_date"
        )
        return line.expiry_date

    # ── Référence de demande de sortie client (facultative, TASK-082) ──────

    @api.model
    def _wms_bl_client_request_field_candidates(self):
        """Noms de champ envisagés pour la référence de demande client.

        `wms_outbound_request` n'est pas une dépendance de ce module
        (non-régression du BL) : il pose `wms_outbound_request_ref`, les
        références client des lignes de la demande. Le premier de ces champs
        qui existe sur `stock.picking` fait foi, même vide : le BL n'imprime
        jamais le numéro de la demande, qui n'est pas une référence du client.
        Sans aucun de ces champs, le BL imprime un champ vide.
        """
        return ("wms_outbound_request_ref",)

    def _wms_client_request_reference(self):
        self.ensure_one()
        for field_name in self._wms_bl_client_request_field_candidates():
            if field_name in self._fields:
                return self[field_name] or ""
        return ""
