# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

# Écritures qui peuvent désigner à la main le colis pris par une ligne, ou
# l'endroit où il va.
_QUARANTINE_GUARDED_FIELDS = {
    "package_id",
    "quant_id",
    "location_id",
    "location_dest_id",
    "move_id",
    "picking_id",
    "quantity",
    "uom_id",
    "lot_id",
    "owner_id",
    "result_package_id",
}

# Écritures qui, sur une ligne faite, déplacent à nouveau du stock : les
# déclencheurs du cœur (``stock.move.line.write``, liste ``triggers``) et la
# quantité ; il annule puis rejoue le mouvement.
_QUARANTINE_DONE_MOVING_FIELDS = {
    "location_id",
    "location_dest_id",
    "lot_id",
    "package_id",
    "result_package_id",
    "owner_id",
    "uom_id",
    "quantity",
    "quant_id",
}


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        # Une ligne créée sur un mouvement fait déplace aussitôt le stock.
        lines._wms_check_quarantine_pick(include_done=True)
        lines.filtered(lambda line: line.state == "done")._wms_check_pallet_content()
        return lines

    def write(self, vals):
        res = super().write(vals)
        if _QUARANTINE_GUARDED_FIELDS & vals.keys():
            # Une ligne faite qu'on corrige déplace du stock : elle aussi.
            self._wms_check_quarantine_pick(
                include_done=bool(_QUARANTINE_DONE_MOVING_FIELDS & vals.keys())
            )
        if (_QUARANTINE_DONE_MOVING_FIELDS | {"product_id"}) & vals.keys():
            self.filtered(lambda line: line.state == "done")._wms_check_pallet_content()
        return res

    def _wms_check_pallet_content(self):
        """Ce qui entre dans le colis d'une palette est son article, à son client.

        Règle « 1 palette = 1 client + 1 article » (``wms.pallet``) : une ligne
        qui dépose de la marchandise dans le colis d'une palette
        (``result_package_id``) doit porter l'article de la palette et un
        propriétaire de la même société cliente. Sans ce contrôle, un transfert
        interne glissait les cartons d'un autre client ou d'un autre article
        dans la palette : ils sortaient du stock réservable de leur client et
        gonflaient le résiduel facturé de la palette.

        Vérifié à la validation (``stock.move._action_done``) et sur une ligne
        faite créée ou corrigée, pas pendant la préparation. Restent permis : le
        déplacement du colis entier (même colis des deux côtés) et une palette
        annulée ; une entrée sans propriétaire (réception, inventaire) n'est
        contrôlée que sur l'article. Le propriétaire d'une ligne sans
        propriétaire est celui de la palette du colis qu'elle prend (stock
        antérieur aux règles de propriétaire, quants sans propriétaire) ; du
        stock libre sans propriétaire n'entre dans la palette d'aucun client.
        """
        lines = self.filtered(
            lambda line: line.result_package_id
            and line.result_package_id != line.package_id
            and line.quantity
        )
        for line in lines:
            pallet = line.result_package_id.sudo().wms_pallet_id.filtered(
                lambda pallet: pallet.state != "cancelled"
            )[:1]
            if not pallet:
                continue
            if line.product_id != pallet.product_id:
                raise UserError(
                    _(
                        "Pallet %(pallet)s holds %(pallet_product)s only: "
                        "%(product)s cannot be put in it.",
                        pallet=pallet.name,
                        pallet_product=pallet.product_id.display_name,
                        product=line.product_id.display_name,
                    )
                )
            if not line.owner_id and line.location_id.usage != "internal":
                # Une entrée sans propriétaire (réception, inventaire) : la
                # marchandise n'appartient encore à aucun autre client.
                continue
            client = pallet.owner_id.commercial_partner_id
            if line._wms_effective_owner().commercial_partner_id != client:
                raise UserError(
                    _(
                        "Pallet %(pallet)s belongs to %(client)s: goods of "
                        "another owner cannot be put in it.",
                        pallet=pallet.name,
                        client=client.display_name,
                    )
                )

    def _wms_effective_owner(self):
        """Propriétaire de la ligne, à défaut celui de la palette de son colis source."""
        self.ensure_one()
        if self.owner_id:
            return self.owner_id.sudo()
        pallet = self.package_id.sudo().wms_pallet_id.filtered(
            lambda pallet: pallet.state != "cancelled"
        )[:1]
        return pallet.owner_id

    def _wms_check_quarantine_pick(self, include_done=False):
        """Une palette en quarantaine ne sort que depuis sa zone.

        Décision du 11 octobre 2026. La réservation l'écarte déjà
        (``stock.quant``, ``stock.move``) ; une ligne saisie à la main passe par
        la recherche stricte et la prendrait quand même, et la validation
        (``stock.move._action_done``) le vérifie encore. Restent permis : les
        inventaires, l'entrée en quarantaine (le colis est alors celui de
        destination), les lignes faites qu'on ne déplace pas, et une ligne
        partie de la zone que ``_wms_check_quarantine_exit`` accepte.
        """
        lines = self.filtered(
            lambda line: line.package_id
            and (include_done or line.state != "done")
            and not line.move_id.is_inventory
        )
        if not lines:
            return
        package_ids = self.env["stock.quant"]._wms_quarantined_package_ids()
        for line in lines.filtered(lambda line: line.package_id.id in package_ids):
            source = (
                line.move_id.location_id
                or line.picking_id.location_id
                or line.location_id
            )
            if source._wms_is_quarantine_area():
                line._wms_check_quarantine_exit()
                continue
            pallet = line.package_id.sudo().wms_pallet_id[:1]
            raise UserError(
                _(
                    "Pallet %(pallet)s is in quarantine: it can only leave from "
                    "the quarantine zone.",
                    pallet=pallet.name or line.package_id.name,
                )
            )

    def _wms_check_pallet_unpack(self):
        """Vider le colis d'une palette reçue hors d'un transfert : un
        responsable du stock seul (décision du 20 octobre 2026).

        ``stock.package.unpack`` et ``stock.quant.move_quants`` (déballés, ou
        vers un autre colis) font un mouvement d'inventaire sans transfert qui
        laisse la marchandise dans le stock, hors du colis : la palette serait
        relue épuisée (``_wms_sync_from_quants``) et sortie de la facture des
        mois suivants. Restent ouverts à l'opérateur : les transferts, le
        déplacement du colis entier et l'inventaire, dont l'écart sort du stock.
        """
        if self.env.su or self.env.user.has_group("stock.group_stock_manager"):
            return
        lines = self.filtered(
            lambda line: line.move_id.is_inventory
            and not line.move_id.picking_id
            and line.package_id
            and line.result_package_id != line.package_id
            and line.location_dest_id.usage == "internal"
        )
        if not lines:
            return
        pallets = (
            self.env["wms.pallet"]
            .sudo()
            .search(
                [
                    ("package_id", "in", lines.package_id.ids),
                    ("state", "not in", ("draft", "cancelled")),
                ]
            )
        )
        if pallets:
            raise AccessError(
                _(
                    "Pallet %s: only a stock manager can take its goods out of its "
                    "package outside a transfer.",
                    ", ".join(pallets.mapped("name")),
                )
            )

    def _wms_check_quarantine_exit(self):
        """Point d'extension : une ligne prend une palette en quarantaine
        depuis sa zone. Sans zone de quarantaine (``wms_relay_zone``, qui
        redéfinit cette méthode), aucune ligne n'arrive ici."""
        self.ensure_one()

    wms_pallet_processed = fields.Boolean(
        string="Entame enregistrée",
        default=False,
        copy=False,
        index=True,
        help=(
            "Marqueur d'audit : la ligne a déjà été prise en compte dans le "
            "réalignement de la quantité résiduelle d'une palette."
        ),
    )

    def _wms_pallet_register_move(self):
        """Réaligner les palettes touchées sur la vérité de leurs quants.

        La version d'origine reconnaissait une sortie au signal « la ligne a un
        `package_id` et pas de `result_package_id` », puis **décrémentait** la
        palette du delta de la ligne. Deux défauts structurels :

        1. Le prédicat n'observait pas la marchandise, il pariait sur un
           comportement du cœur qui n'est pas systématique (colis réutilisable,
           contexte `bypass_entire_pack`).
        2. La décrémentation était un lire-modifier-écrire sans verrou, et
           divergeait fatalement de l'action de recalcul, qui, elle, lisait les
           quants.

        On ne regarde donc plus que ceci : quelles palettes ce mouvement
        touche-t-il, et que disent les quants de leur colis **après** que le
        cœur a fait son travail. La quantité de la ligne ne sert plus qu'à
        orienter l'imputation FEFO sur le bon lot.

        `wms_pallet_processed` reste posé : il n'est plus nécessaire à
        l'idempotence — reposer une valeur absolue est idempotent par
        construction — mais il documente les lignes déjà prises en compte et
        évite de relire les quants sans raison.
        """
        candidates = self.filtered(
            lambda line: line.state == "done"
            and not line.wms_pallet_processed
            and (line.package_id or line.result_package_id)
        )
        if not candidates:
            return
        package_ids = list(set(candidates.package_id.ids) | set(candidates.result_package_id.ids))
        pallets = self.env["wms.pallet"].search([("package_id", "in", package_ids)])
        for pallet in pallets:
            package = pallet.package_id
            # Une ligne qui sort du colis sans y être remise désigne le lot que
            # le magasinier a effectivement prélevé ; c'est la seule information
            # que la ligne apporte encore.
            outgoing = candidates.filtered(
                lambda line, pkg=package: line.package_id == pkg
                and line.result_package_id != pkg
            )
            lot_hints = {}
            for line in outgoing:
                if line.lot_id:
                    lot_hints[line.lot_id.id] = lot_hints.get(line.lot_id.id, 0) + int(
                        line.quantity
                    )
            pallet._wms_sync_from_quants(lot_hints=lot_hints)
        # Marchandise sans palette : la société stocke aussi son
        # propre matériel, qui n'a aucune raison d'être palettisé — les lignes
        # sont marquées comme les autres, sans effet.
        candidates.write({"wms_pallet_processed": True})
