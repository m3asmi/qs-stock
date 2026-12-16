# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from datetime import date

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, LockError, UserError, ValidationError

from .reception_control_interface import (
    SERVER_GUARD,
    SERVER_GUARD_CONTEXT_KEY,
    has_server_guard,
)

CONDITION_SELECTION = [
    ("good", "Good"),
    ("acceptable", "Acceptable"),
    ("not_acceptable", "Not acceptable"),
]

# Immatriculation, chauffeur et température existent aussi sur la réception
# (`wms_reports`, optionnel). La fiche est la source, la réception la suit ;
# une correction faite sur la réception revient sur la fiche. Seule une
# valeur qui diffère est recopiée : le retour trouve des valeurs égales et
# s'arrête de lui-même, sans contexte qu'un appel RPC pourrait poser.
PICKING_MIRROR_FIELDS = {
    "truck_plate": "wms_vehicle_plate",
    "driver_name": "wms_driver_name",
    "vehicle_temperature": "wms_temperature",
}


def mirror_differs(left, right):
    """Une chaîne vide et False sont la même absence de valeur."""
    return (left or False) != (right or False)


class WmsReceptionControl(models.Model):
    """Section A de la fiche — en-tête de la fiche de contrôle de réception.

    La fiche est un événement daté : elle porte le contexte de l'arrivée
    (camion, N° BL client, réceptionniste, palettes annoncées vs. reçues),
    distinct de la palette qui conserve son propre état. C'est le contrôle
    physique qui confirme la quantité réellement entrée dans le WMS.

    Le rapprochement annoncé / reçu vit ici : ``announced_pallet_qty`` vient
    du listing (TASK-061) quand il existe, ``received_pallet_qty`` est le
    nombre de lignes de contrôle réellement saisies et fait foi pour le stock
    entré (INV-060).
    """

    _name = "wms.reception.control"
    _description = "Reception Control Sheet"
    _order = "id desc"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _rec_name = "name"
    _check_company_auto = True
    _EVIDENCE_FIELDS = frozenset(
        {
            "arrival_datetime",
            "client_bl_number",
            "truck_plate",
            "carrier_id",
            "driver_name",
            "bl_attachment_ids",
            "driver_identity_number",
            "client_order_number",
            "seal_number",
            "vehicle_temperature",
            "vehicle_condition",
            "pallet_condition",
            "arrangement_condition",
            "temperature_condition",
        }
    )
    _CONTROL_VALIDATION_FIELDS = frozenset(
        {"control_validated_by", "control_validated_date"}
    )

    name = fields.Char(
        string="Reference",
        required=True,
        readonly=True,
        copy=False,
        index=True,
        default=lambda self: _("New"),
    )
    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Reception Picking",
        ondelete="restrict",
        index=True,
        check_company=True,
        required=True,
    )
    pallet_value_blocker = fields.Char(
        string="Missing Pallet Values",
        compute="_compute_pallet_value_blocker",
    )

    @api.depends(
        "picking_id.wms_reception_ready_blocker",
        "picking_id.state",
        "line_ids.pallet_id.declared_value",
        "line_ids.pallet_id.state",
    )
    @api.depends_context("lang")
    def _compute_pallet_value_blocker(self):
        for control in self:
            control.pallet_value_blocker = control.picking_id.wms_reception_ready_blocker

    def action_open_reception_pallets(self):
        self.ensure_one()
        picking = self.picking_id
        if hasattr(picking, "action_view_wms_pallets"):
            return picking.action_view_wms_pallets()
        return {
            "type": "ir.actions.act_window",
            "name": _("Reception"),
            "res_model": "stock.picking",
            "view_mode": "form",
            "res_id": picking.id,
        }
    listing_id = fields.Many2one(
        comodel_name="wms.reception.listing",
        string="Listing client",
        ondelete="restrict",
        index=True,
        check_company=True,
        help="Annoncé quand la réception est prévue ; vide sur le circuit "
        "urgent (arrivage non annoncé).",
    )
    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        index=True,
        check_company=False,
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )
    arrival_datetime = fields.Datetime(
        string="Arrival",
        default=fields.Datetime.now,
        required=True,
    )
    client_bl_number = fields.Char(string="Client BL Number")
    bl_attachment_ids = fields.Many2many(
        comodel_name="ir.attachment",
        string="Original Document",
        help="Document d'origine attaché à la réception.",
    )
    truck_plate = fields.Char(string="Truck Plate")
    # Décision du 9 octobre 2026 : l'arrivée nomme le transporteur, choisi
    # parmi les contacts, et le chauffeur. L'assistant d'arrivée exige le
    # transporteur ; la fiche ne l'impose pas, car celles ouvertes avant cette
    # décision, ou à la main depuis la réception, n'en ont pas.
    carrier_id = fields.Many2one(
        comodel_name="res.partner",
        string="Carrier",
        check_company=True,
        domain=lambda self: self.env["res.partner"]._wms_carrier_domain(),
    )
    driver_name = fields.Char()
    # Bon d'entrée (12 octobre 2026). La pièce d'identité du chauffeur n'est
    # lue que par la réception et les responsables (décision de Rachid) :
    # ni Finance, ni Commercial, ni le portail ; jamais recopiée ni suivie
    # dans le chatter.
    driver_identity_number = fields.Char(
        string="Driver ID Card Number",
        groups="stock.group_stock_user",
        copy=False,
    )
    # Le N° BL client est le bon de livraison du client ; le bon d'entrée
    # papier porte en plus le numéro de sa commande.
    client_order_number = fields.Char(string="Client Order Number")
    seal_number = fields.Char(string="Seal Number")
    # Pas une mesure : non saisie sur une partie des réceptions, elle est écrite
    # à 0 (Float sans vide), et une moyenne compterait de faux 0 °C.
    vehicle_temperature = fields.Float(
        string="Vehicle Temperature (°C)",
        digits=(16, 1),
        aggregator=None,
    )
    vehicle_condition = fields.Selection(
        selection=CONDITION_SELECTION, string="Vehicle Condition"
    )
    pallet_condition = fields.Selection(
        selection=CONDITION_SELECTION, string="Pallets Condition"
    )
    arrangement_condition = fields.Selection(
        selection=CONDITION_SELECTION, string="Arrangement Condition"
    )
    temperature_condition = fields.Selection(
        selection=CONDITION_SELECTION, string="Temperature Condition"
    )
    chamber_location_ids = fields.Many2many(
        comodel_name="stock.location",
        string="Chambers",
        compute="_compute_chamber_location_ids",
        help="Chambres où les palettes de la fiche sont rangées.",
    )
    total_carton_qty = fields.Integer(
        string="Total Cartons",
        compute="_compute_total_carton_qty",
    )
    receptionist_id = fields.Many2one(
        comodel_name="res.users",
        string="Receptionist",
        default=lambda self: self.env.user,
        required=True,
        readonly=True,
    )
    announced_pallet_qty = fields.Integer(
        string="Announced Pallets",
        compute="_compute_announced_pallet_qty",
        store=True,
        help="Palettes annoncées par le listing.",
    )
    received_pallet_qty = fields.Integer(
        string="Received Pallets",
        compute="_compute_received_pallet_qty",
        store=True,
        help="Nombre de palettes contrôlées (une palette multi-lots a une "
        "ligne par lot) — c'est lui qui fait foi pour le stock entré, et non "
        "l'annoncé.",
    )
    gap_pallet_qty = fields.Integer(
        string="Gap (announced - received)",
        compute="_compute_gap_pallet_qty",
        store=True,
        help="Écart annoncé / reçu : toute différence est signalée.",
    )
    line_ids = fields.One2many(
        comodel_name="wms.reception.control.line",
        inverse_name="control_id",
        string="Control Lines",
    )
    _WMS_OVERSIZE_RECIPIENTS_PARAM = "wms_reception_control.oversize_recipient_ids"
    state = fields.Selection(
        selection=[
            ("to_check", "À contrôler"),
            ("checking", "En contrôle"),
            ("with_reserves", "Avec réserves"),
            ("validated", "Validée"),
        ],
        default="to_check",
        required=True,
        index=True,
    )
    gap_observation = fields.Text(
        string="Announced / Received Discrepancy",
        readonly=True,
        tracking=True,
        help="Tout écart annoncé / reçu génère une observation.",
    )
    # « Valider le contrôle » (tâche 69, point 3) : qui a terminé le constat et
    # quand. Posés par le serveur seulement ; la fiche garde sa machine à états
    # et la réception sa validation.
    control_validated_by = fields.Many2one(
        comodel_name="res.users",
        string="Control Validated By",
        readonly=True,
        copy=False,
        tracking=True,
    )
    control_validated_date = fields.Datetime(
        string="Control Validated On",
        readonly=True,
        copy=False,
    )
    lines_locked = fields.Boolean(
        string="Lines Locked",
        compute="_compute_lines_locked",
        help="The control is validated and the current user is not a stock "
        "manager: the lines are read-only.",
    )

    _name_uniq = models.Constraint(
        "unique(name)",
        "A reception control reference must be unique.",
    )
    _picking_uniq = models.Constraint(
        "unique(picking_id)",
        "A reception picking can only have one physical control sheet.",
    )

    @api.depends(
        "picking_id",
        "listing_id.line_ids.pallet_id",
        "listing_id.line_ids.state",
    )
    def _compute_announced_pallet_qty(self):
        for control in self:
            listing = control.listing_id
            # Les palettes annoncées : nombre de palettes distinctes du
            # listing confirmé, à défaut le nombre de lignes valides.
            announced = 0
            if listing:
                eligible = control._wms_expected_listing_lines(
                    listing.line_ids.filtered(
                        lambda line: line.state in ("valid", "imported")
                    )
                )
                announced = len(
                    eligible.filtered("pallet_id").mapped("pallet_id")
                )
                if not announced:
                    announced = len(eligible)
            control.announced_pallet_qty = announced

    @api.depends("line_ids.pallet_id")
    def _compute_received_pallet_qty(self):
        # Des palettes, pas des lignes : une palette multi-lots en a une par lot.
        for control in self:
            control.received_pallet_qty = len(control.line_ids.pallet_id)

    @api.depends("announced_pallet_qty", "received_pallet_qty")
    def _compute_gap_pallet_qty(self):
        for control in self:
            control.gap_pallet_qty = (
                control.announced_pallet_qty - control.received_pallet_qty
            )

    @api.depends("line_ids.validated_location_id")
    def _compute_chamber_location_ids(self):
        """La chambre de chaque emplacement validé, à défaut l'emplacement.

        La chambre vient de ``wms_warehouse_plan``, optionnel : sans lui, ou
        pour un emplacement hors chambre, l'emplacement validé est imprimé.
        """
        for control in self:
            locations = control.line_ids.validated_location_id
            if "wms_chamber_id" in locations._fields:
                chambers = locations.browse(
                    [(loc.wms_chamber_id or loc).id for loc in locations]
                )
            else:
                chambers = locations
            control.chamber_location_ids = chambers

    @api.depends("line_ids.carton_qty")
    def _compute_total_carton_qty(self):
        for control in self:
            control.total_carton_qty = sum(control.line_ids.mapped("carton_qty"))

    @api.depends("control_validated_date")
    @api.depends_context("uid")
    def _compute_lines_locked(self):
        manager = self._wms_manages_validated_controls()
        for control in self:
            control.lines_locked = bool(control.control_validated_date) and not manager

    def _wms_slip_driver_identity(self):
        """Le numéro de pièce d'identité, si l'utilisateur peut le lire.

        Le bon d'entrée s'imprime aussi par Finance, qui lit la fiche sans
        lire ce champ : il n'y est alors pas imprimé.
        """
        self.ensure_one()
        field = self._fields["driver_identity_number"]
        if not self.has_field_access(field, "read"):
            return False
        return self.driver_identity_number

    def _wms_slip_groups(self):
        """Les lignes regroupées du bon d'entrée, triées pour l'impression.

        Une ligne par article, lot, DLC, cartons par palette et code article
        client : une palette pleine et une palette entamée du même lot font
        deux lignes, comme sur le papier du client ; deux codes aussi. Les
        cartons par palette sont la somme des lignes de contrôle d'une même
        palette pour cet article, ce lot et cette DLC : une palette dont le
        lot est réparti sur deux lignes compte une fois, avec tous ses
        cartons. Les palettes restent traçables sur les lignes de contrôle.
        """
        self.ensure_one()
        lines_by_pallet = {}
        for line in self.line_ids:
            key = (line.pallet_id, line.product_id, line.lot_id, line.expiry_date)
            lines_by_pallet[key] = lines_by_pallet.get(key, line.browse()) | line
        lines_by_key = {}
        for (pallet, product, lot, expiry_date), lines in lines_by_pallet.items():
            key = (
                product,
                lot,
                expiry_date,
                sum(lines.mapped("carton_qty")),
                pallet.client_product_code or "",
            )
            lines_by_key[key] = lines_by_key.get(key, lines.browse()) | lines
        groups = []
        for key, lines in lines_by_key.items():
            product, lot, expiry_date, per_pallet, code = key
            groups.append(
                {
                    "product": product,
                    "lot": lot,
                    "expiry_date": expiry_date,
                    "cartons_per_pallet": per_pallet,
                    "carton_qty": sum(lines.mapped("carton_qty")),
                    "pallet_count": len(lines.pallet_id),
                    "client_product_code": code,
                    "lines": lines,
                }
            )
        groups.sort(
            key=lambda group: (
                group["product"].display_name or "",
                group["product"].id,
                group["lot"].name or "",
                -group["cartons_per_pallet"],
                group["expiry_date"] or date.min,
                group["client_product_code"],
            )
        )
        return groups

    def _wms_slip_total_volume(self):
        """Le volume total en m³ : chaque palette reçue une fois, L × l × H."""
        self.ensure_one()
        # Par palette, pas par format : ``mapped("dimension_id")`` dédoublonne.
        volume_mm3 = sum(
            pallet.dimension_id.length_mm
            * pallet.dimension_id.width_mm
            * pallet.dimension_id.height_mm
            for pallet in self.line_ids.pallet_id
        )
        return round(volume_mm3 / 1e9, 2)

    @api.onchange("picking_id")
    def _onchange_picking_id(self):
        """Dériver le client et le listing de la réception choisie.

        Les deux sont connus de la base au moment où l'on choisit la
        réception, et `_check_reception_consistency` exige déjà qu'ils
        concordent. Les faire ressaisir à l'arrivée du camion, c'est demander
        à l'opérateur de reproduire de mémoire une valeur que la contrainte
        refusera s'il se trompe.

        Sans le listing, `palettes_announced` reste à zéro et le
        rapprochement annoncé / reçu de la Section A affiche un écart qui
        n'existe pas — constaté sur la base de recette le 2026-09-20 : « annoncées 0,
        reçues 1, écart -1 » pour une réception née d'un listing de trois
        palettes.

        Le client est dérivé **de façon autoritaire**, y compris sur un
        client déjà saisi : la contrainte refuse tout client différent de
        celui du transfert, donc une saisie qui diverge est de toute façon
        invalide, et la conserver ne ferait que retarder le refus jusqu'à
        l'enregistrement. Le listing, lui, n'est posé que s'il est vide : un
        opérateur peut légitimement en rattacher un autre.
        """
        for control in self:
            picking = control.picking_id
            if not picking:
                continue
            if "owner_id" in picking._fields:
                # Ne dériver que d'un propriétaire posé : la contrainte
                # compare à `picking.owner_id`, donc recopier `partner_id`
                # quand `owner_id` est vide fabriquerait l'incohérence.
                if picking.owner_id:
                    control.owner_id = picking.owner_id
            elif picking.partner_id:
                control.owner_id = picking.partner_id
            if not control.listing_id:
                control.listing_id = picking.wms_reception_listing_id
            if control.listing_id and not control.line_ids:
                control.line_ids = control._wms_prefill_line_commands(
                    control.listing_id
                )

    @api.model
    def _wms_prefill_line_commands(self, listing):
        """Une ligne par palette annoncée par le listing, dans son ordre.

        Décision de l'exploitant du 2026-09-23 : l'information se saisit une
        seule fois. La fiche reprend ce que le listing annonce ; l'opérateur
        corrige ce qui diffère. Le rapprochement annoncé / reçu est inchangé :
        une ligne laissée telle quelle n'est pas un écart, une ligne corrigée
        en est un.

        Cartons = somme annoncée pour la palette ; quantité = cartons, selon
        la convention constatée sur la base de recette (1 unité = 1 carton). Lot et
        DLC ne sont repris que si la palette n'en annonce qu'un.

        Une palette multi-lots (décision du 11 octobre 2026) donne une ligne
        par lot de palette, avec son lot, sa DLC et ses cartons, quand la
        société du listing l'accepte (``wms_accept_multi_lot_pallet``). Sans
        ce réglage, elle n'est pas reprise : une ligne de contrôle la refuse
        (``_check_pallet_identity``), et la proposer rendrait la fiche entière
        impossible à enregistrer.

        Réception à l'aveugle (R3, ``res.partner.wms_blind_reception``) : pour
        un client qui l'a demandée, la ligne ne reprend que la palette et
        l'article. Cartons, quantité, lot, DLC et poids sont comptés sans voir
        l'annonce ; l'écart reste calculé contre le listing
        (``_sync_gap_observation``), pas contre la fiche.
        """
        blind = listing.owner_id.commercial_partner_id.wms_blind_reception
        accept_multi_lot = listing.company_id.wms_accept_multi_lot_pallet
        announced = listing.line_ids.filtered(
            lambda line: (
                line.state == "imported"
                and line.pallet_id
                and (accept_multi_lot or len(line.pallet_id.lot_line_ids) <= 1)
            )
        )
        if len(self) == 1:
            announced = self._wms_expected_listing_lines(announced)
        commands = []
        for pallet in announced.pallet_id:
            lines = announced.filtered(lambda line, p=pallet: line.pallet_id == p)
            if len(pallet.lot_line_ids) > 1:
                commands += self._wms_prefill_pallet_lot_commands(
                    pallet, lines, blind
                )
                continue
            # Le lot est porté par l'allocation de la palette : la ligne de
            # listing ne garde que son nom (``lot_name``).
            lots = lines.lot_id | pallet.lot_line_ids.lot_id
            # La DLC est celle du lot de palette, comme pour une palette
            # multi-lots : un lot qui existait y a gardé la sienne, pas celle
            # du listing (wms.reception.listing._materialize_pallet_lots).
            # Des DLC contradictoires dans le listing ne sont jamais tranchées
            # en silence : aucune n'est proposée, comme avant.
            expiries = set(lines.filtered("expiry_date").mapped("expiry_date"))
            if len(expiries) <= 1:
                expiries = set(
                    pallet.lot_line_ids.filtered("expiry_date").mapped("expiry_date")
                ) or expiries
            cartons = sum(lines.mapped("quantity"))
            product = pallet.product_id
            identity = {
                "pallet_id": pallet.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
            }
            if blind:
                commands.append(fields.Command.create(identity))
                continue
            commands.append(
                fields.Command.create(
                    {
                        **identity,
                        "carton_qty": cartons,
                        "quantity": cartons,
                        "lot_id": lots.id if len(lots) == 1 else False,
                        "expiry_date": (
                            expiries.pop() if len(expiries) == 1 else False
                        ),
                        "weight": sum(lines.mapped("weight")),
                        # Le prix au kilo que le listing annonce, même sans poids.
                        "unit_price_kg": listing._wms_announced_unit_price(lines),
                    }
                )
            )
        return commands

    @api.model
    def _wms_prefill_pallet_lot_commands(self, pallet, lines, blind):
        """Une ligne par lot d'une palette multi-lots, dans l'ordre de ses lots.

        Lot, DLC et cartons viennent du lot de palette ; le poids, des lignes
        du listing qui annoncent ce lot. Chaque ligne du listing ne compte
        qu'une fois : les lignes sans lot vont au premier lot sans nom.
        """
        product = pallet.product_id
        commands = []
        weighed = lines.browse()
        for allocation in pallet.lot_line_ids:
            identity = {
                "pallet_id": pallet.id,
                "pallet_lot_id": allocation.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
            }
            if blind:
                commands.append(fields.Command.create(identity))
                continue
            lot_name = allocation.lot_id.name or False
            announcing = (lines - weighed).filtered(
                lambda line, name=lot_name: (line.lot_name or False) == name
            )
            weighed |= announcing
            commands.append(
                fields.Command.create(
                    {
                        **identity,
                        "carton_qty": allocation.carton_qty,
                        "quantity": allocation.carton_qty,
                        "lot_id": allocation.lot_id.id,
                        "expiry_date": allocation.expiry_date,
                        "weight": sum(announcing.mapped("weight")),
                        "unit_price_kg": self.env[
                            "wms.reception.listing"
                        ]._wms_announced_unit_price(announcing),
                    }
                )
            )
        return commands

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_bl_attachment_commands(vals.get("bl_attachment_ids"))
            vals["receptionist_id"] = self.env.user.id
            # La réception peut venir d'un défaut du contexte (bouton, RPC) :
            # Odoo ne l'applique qu'au fond de ``create``, après ce qui suit.
            picking = self.env["stock.picking"].browse(
                vals.get("picking_id") or self.env.context.get("default_picking_id")
            )
            picking.lock_for_update()
            picking.invalidate_recordset()
            owner = self.env["res.partner"].browse(vals.get("owner_id"))
            if (
                "owner_id" in picking._fields
                and picking
                and not picking.owner_id
            ):
                picking.owner_id = owner
            if vals.get(
                "state", "to_check"
            ) != "to_check" and not has_server_guard(self):
                raise AccessError(
                    _("Reception control transitions are server-managed.")
                )
            if (
                vals.get("control_validated_by") or vals.get("control_validated_date")
            ) and not has_server_guard(self):
                raise AccessError(_("The control validation is server-managed."))
            vals["name"] = self.env["ir.sequence"].next_by_code(
                "wms.reception.control"
            ) or _("New")
            # Ce que la réception porte déjà, la fiche le reprend, sauf ce que
            # la création dit elle-même (0 °C, chauffeur vidé).
            for control_field, picking_field in PICKING_MIRROR_FIELDS.items():
                if (
                    picking_field in picking._fields
                    and control_field not in vals
                    and picking[picking_field]
                ):
                    vals[control_field] = picking[picking_field]
            # Comme l'onchange : la fiche d'une réception annoncée lit son
            # listing, même créée par RPC, où l'onchange ne joue pas. Sans lui,
            # ou avec un autre, elle cacherait les palettes annoncées comptées
            # en deçà, et la dispense de scan qu'elles retirent.
            # ``_check_reception_identity`` refuse tout autre listing.
            if not vals.get("listing_id") and picking.wms_reception_listing_id:
                vals["listing_id"] = picking.wms_reception_listing_id.id
        controls = super().create(vals_list)
        controls._bind_bl_attachment_uploads()
        controls._sync_gap_observation()
        controls._invalidate_tier_approvals()
        controls._wms_mirror_to_picking()
        return controls

    def write(self, vals):
        identity_fields = {
            "picking_id",
            "listing_id",
            "owner_id",
            "company_id",
        }
        self._lock_and_refresh_state()
        if identity_fields & vals.keys():
            raise AccessError(
                _("The reception control identity cannot be changed.")
            )
        if "name" in vals:
            raise AccessError(
                _("The reception control reference is server-managed.")
            )
        if "receptionist_id" in vals:
            raise AccessError(
                _("The receptionist identity cannot be changed.")
            )
        if "gap_observation" in vals and not has_server_guard(self):
            raise AccessError(
                _("The discrepancy observation is server-managed.")
            )
        if "state" in vals and not has_server_guard(self):
            raise AccessError(
                _("Reception control transitions are server-managed.")
            )
        if self._CONTROL_VALIDATION_FIELDS & vals.keys() and not has_server_guard(
            self
        ):
            raise AccessError(_("The control validation is server-managed."))
        if (
            self.filtered(lambda control: control.state == "validated")
            and vals
        ):
            raise AccessError(
                _("A validated reception control cannot be altered.")
            )
        if "bl_attachment_ids" in vals:
            self._check_bl_attachment_commands(vals["bl_attachment_ids"])
        result = super().write(vals)
        if "bl_attachment_ids" in vals:
            self._bind_bl_attachment_uploads()
        if "listing_id" in vals:
            self._sync_gap_observation()
            self._recompute_reserves()
        if self._EVIDENCE_FIELDS & vals.keys():
            self._invalidate_tier_approvals()
        if PICKING_MIRROR_FIELDS.keys() & vals.keys():
            self._wms_mirror_to_picking()
        return result

    @api.model
    def _wms_oversize_internal_partners(self, partners):
        """Reject portal and shared contacts, including ones hidden by rules."""
        internal = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and not any(user.share for user in partner.user_ids)
        )
        return partners.browse(internal.ids)

    @api.model
    def _wms_oversize_configured_recipients(self):
        """Keep active internal contacts even before they have an email."""
        raw = self.env["ir.config_parameter"].sudo().get_str(
            self._WMS_OVERSIZE_RECIPIENTS_PARAM, ""
        ) or ""
        ids = [
            int(part)
            for part in raw.replace(";", ",").split(",")
            if part.strip().isdigit()
        ]
        partners = self.env["res.partner"].browse(ids).exists()
        return self._wms_oversize_internal_partners(partners)

    @api.model
    def _wms_oversize_company_recipients(self, partners, company):
        """A shared contact is eligible only if all its users can read company."""
        allowed = partners.sudo().with_context(active_test=True).filtered(
            lambda partner: partner.user_ids
            and all(company in user.company_ids for user in partner.user_ids)
        )
        return partners.browse(allowed.ids)

    @api.model
    def _cron_wms_oversize_digest(self):
        """Queue the daily company digest; mark each reception only after queueing."""
        controls = self.sudo().search(
            [
                ("line_ids.oversized_pallet", "=", True),
                ("picking_id.oversize_digest_date", "=", False),
            ],
            order="company_id, id",
        )
        mails = self.env["mail.mail"]
        configured = self._wms_oversize_configured_recipients()
        if not configured:
            return mails
        for company, company_controls in controls.grouped("company_id").items():
            # A second run, including a manual invocation, waits for the next
            # local business day; the company row serializes concurrent runs.
            try:
                company.lock_for_update(allow_referencing=True)
            except LockError:
                # SKIP LOCKED leaves the transaction usable; this company
                # remains pending while the others can still be reported.
                continue
            company_day = fields.Date.context_today(
                company.with_context(tz=company.tz or "UTC")
            )
            company.invalidate_recordset(["wms_oversize_last_digest_date"])
            if company.wms_oversize_last_digest_date == company_day:
                continue
            recipients = self._wms_oversize_company_recipients(
                configured, company
            ).filtered("email")
            if not recipients:
                continue
            try:
                # Control creation locks the picking first; keep that order to
                # avoid waiting on a concurrent replacement of a control.
                company_controls.picking_id.lock_for_update()
                company_controls.lock_for_update()
            except LockError:
                continue
            company_controls.invalidate_recordset(["line_ids"])
            company_controls.picking_id.invalidate_recordset(["oversize_digest_date"])
            pending = company_controls.filtered(
                lambda control: not control.picking_id.oversize_digest_date
                and any(control.line_ids.mapped("oversized_pallet"))
            )
            if not pending:
                continue
            rows = Markup("").join(
                Markup("<li>%s — %s — %s</li>")
                % (
                    control.picking_id.name,
                    control.owner_id.display_name,
                    ", ".join(
                        control.line_ids.filtered("oversized_pallet").pallet_id.mapped("name")
                    ),
                )
                for control in pending
            )
            mail = self.env["mail.mail"].sudo().with_company(company).create(
                {
                    "subject": _("Oversized pallets at reception: %s", len(pending)),
                    "body_html": Markup("<p>%s</p><ul>%s</ul>")
                    % (_("Receptions with oversized pallets:"), rows),
                    "recipient_ids": [(6, 0, recipients.ids)],
                    "auto_delete": False,
                }
            )
            # The sole server-owned marker must not alter or wait for OCA tier
            # reviews; this bypass applies only to this one-field write.
            pending.picking_id.with_context(
                **{
                    SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD,
                    "skip_validation_check": True,
                }
            ).write({"oversize_digest_date": company_day})
            company.with_context(
                **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
            ).write({"wms_oversize_last_digest_date": company_day})
            mails |= mail
        return mails

    def _wms_mirror_to_picking(self):
        """La réception suit la fiche : immatriculation, chauffeur, température.

        Sans ``wms_reports``, la réception n'a pas ces champs : rien à suivre.
        Seul ce qui diffère est écrit : une écriture venue de la réception y
        trouve déjà ses valeurs et ne lui revient pas.
        """
        for control in self:
            picking = control.picking_id
            changes = {
                picking_field: control[control_field]
                for control_field, picking_field in PICKING_MIRROR_FIELDS.items()
                if picking_field in picking._fields
                and mirror_differs(picking[picking_field], control[control_field])
            }
            if changes:
                picking.write(changes)

    def unlink(self):
        self._lock_and_refresh_state(allow_referencing=False)
        if self.filtered(lambda control: control.state == "validated"):
            # Read under the lock just taken, before the approvals go: @api.ondelete would
            # follow both.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(
                _("A validated reception control cannot be deleted.")
            )
        self._invalidate_tier_approvals()
        # Les lignes partent par cascade, sans leur ``unlink`` : le colis vide
        # né avec chacune part aussi (décision du 12 novembre 2026).
        pallets = self.line_ids.pallet_id
        result = super().unlink()
        self.env["wms.reception.control.line"]._wms_drop_unused_packages(pallets)
        return result

    def _check_bl_attachment_commands(self, commands):
        """Only accept new uploads or files already owned by this control."""
        if not commands:
            return
        for command in commands:
            operation = command[0]
            if operation == 0:
                continue
            if operation == 5:
                continue
            if operation == 6:
                attachment_ids = command[2]
            elif operation in (1, 2, 3, 4):
                attachment_ids = [command[1]]
            else:
                raise ValidationError(_("Unsupported attachment operation."))
            attachments = self.env["ir.attachment"].browse(attachment_ids).exists()
            if len(attachments) != len(attachment_ids):
                raise ValidationError(_("An attachment does not exist."))
            for attachment in attachments:
                if not self or len(self) != 1:
                    raise AccessError(
                        _("Existing attachments cannot be bound while creating a control.")
                    )
                if (
                    attachment.res_model != self._name
                    or attachment.res_id != self.id
                    or attachment.company_id != self.company_id
                ):
                    raise AccessError(
                        _("An attachment must already belong to this reception control.")
                    )

    def _bind_bl_attachment_uploads(self):
        for control in self:
            for attachment in control.bl_attachment_ids:
                if not attachment.res_model and not attachment.res_id:
                    attachment.write(
                        {
                            "res_model": control._name,
                            "res_id": control.id,
                            "company_id": control.company_id.id,
                        }
                    )
                if (
                    attachment.res_model != control._name
                    or attachment.res_id != control.id
                    or attachment.company_id != control.company_id
                ):
                    raise ValidationError(
                        _("An attachment must belong to this reception control.")
                    )

    def _invalidate_tier_approvals(self):
        """Discard approvals before any changed evidence can be finalized.

        A tier-enabled picking has to expose the upstream reset API.  Continuing
        without it would allow a former approval to authorize new evidence.
        """
        for picking in self.mapped("picking_id"):
            picking.lock_for_update()
            picking.invalidate_recordset()
            if "review_ids" not in picking._fields:
                continue
            restart = getattr(picking, "restart_validation", None)
            if not callable(restart):
                raise AccessError(
                    _("Reception evidence cannot change because tier approvals cannot be reset.")
                )
            restart()
            picking.invalidate_recordset(
                ["review_ids", "validation_status", "validated"]
            )
            if picking.review_ids or (
                "validation_status" in picking._fields
                and picking.validation_status == "validated"
            ) or ("validated" in picking._fields and picking.validated):
                raise ValidationError(
                    _("Reception evidence cannot change because tier approval reset failed.")
                )

    def _lock_and_refresh_state(self, *, allow_referencing=True):
        """Prevent validation and evidence mutation from crossing
        transactions.
        """
        self.lock_for_update(allow_referencing=allow_referencing)
        self.invalidate_recordset(["state", "line_ids", "control_validated_date"])
        self.line_ids.invalidate_recordset()

    @api.constrains("picking_id", "listing_id", "owner_id", "company_id")
    def _check_reception_identity(self):
        for control in self:
            if control.picking_id.picking_type_code != "incoming":
                raise ValidationError(
                    _(
                        "A reception control must reference an incoming "
                        "picking."
                    )
                )
            if control.picking_id.state in ("done", "cancel"):
                raise ValidationError(
                    _(
                        "A reception control cannot be created for a done or "
                        "cancelled picking."
                    )
                )
            if control.picking_id.company_id != control.company_id:
                raise ValidationError(
                    _("The control company must match the picking company.")
                )
            if (
                "owner_id" in control.picking_id._fields
                and control.picking_id.owner_id != control.owner_id
            ):
                raise ValidationError(
                    _("The control owner must match the picking owner.")
                )
            listing = control.listing_id
            announced = control.picking_id.wms_reception_listing_id
            if announced and listing != announced:
                raise ValidationError(
                    _(
                        "The control of a reception announced by a listing "
                        "must reference that listing."
                    )
                )
            if not listing:
                continue
            if listing.company_id != control.company_id:
                raise ValidationError(
                    _("The control company must match the listing company.")
                )
            if listing.owner_id != control.owner_id:
                raise ValidationError(
                    _("The control owner must match the listing owner.")
                )
            if (
                listing.picking_id
                and listing.picking_id != control.picking_id
                and control.picking_id.wms_reception_listing_id != listing
            ):
                raise ValidationError(
                    _("The control picking must match the listing picking.")
                )

    def action_start_checking(self):
        """Place the sheet in checking state on the first physical input."""
        for control in self:
            if control.state == "to_check":
                control.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
                ).write({"state": "checking"})

    def action_print_pallet_labels(self):
        """Imprimer les étiquettes des palettes de la fiche, la plus profonde
        d'abord (décision du 8 octobre 2026). Bouton public : il ne demande que
        de lire la fiche."""
        self.check_access("read")
        return self.line_ids.pallet_id._wms_action_print_labels()

    def action_validate_control(self):
        """« Valider le contrôle » : le constat à quai est terminé.

        Note qui et quand ; les lignes ne changent plus ensuite que par un
        responsable de stock (``_check_lines_editable``). Refusé tant qu'une
        ligne est « À compléter ». L'état de la fiche et la validation de la
        réception ne changent pas : ce bouton ne bloque rien d'autre.
        """
        self.check_access("write")
        self._lock_and_refresh_state()
        for control in self:
            control._wms_check_control_open()
            if control.control_validated_date:
                raise UserError(
                    _("The control of %(sheet)s is already validated.", sheet=control.name)
                )
            incomplete = control.line_ids.filtered(
                lambda line: line.line_status == "to_complete"
            )
            if incomplete:
                raise UserError(
                    _(
                        "The control cannot be validated while a line is to "
                        "complete: %(pallets)s",
                        pallets=", ".join(incomplete.pallet_id.mapped("name")),
                    )
                )
        self.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {
                "control_validated_by": self.env.uid,
                "control_validated_date": fields.Datetime.now(),
            }
        )
        return True

    def action_reopen_control(self):
        """« Rouvrir le contrôle » : réservé au responsable de stock, vérifié
        ici et non seulement caché dans la vue."""
        self.check_access("write")
        if not self._wms_manages_validated_controls():
            raise AccessError(_("Only a stock manager can reopen a validated control."))
        self._lock_and_refresh_state()
        for control in self:
            control._wms_check_control_open()
        self.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {"control_validated_by": False, "control_validated_date": False}
        )
        return True

    def _wms_check_control_open(self):
        self.ensure_one()
        if self.state == "validated":
            raise UserError(
                _(
                    "The reception of %(sheet)s is done: its control can no "
                    "longer change.",
                    sheet=self.name,
                )
            )

    def _wms_manages_validated_controls(self):
        """Un responsable de stock (ou le serveur) modifie et rouvre un
        contrôle validé."""
        return self.env.su or self.env.user.has_group("stock.group_stock_manager")

    def _check_lines_editable(self):
        """Les lignes d'un contrôle validé ne changent que par un responsable."""
        if self._wms_manages_validated_controls():
            return
        if self.filtered("control_validated_date"):
            raise AccessError(
                _(
                    "The control of this reception is validated: only a stock "
                    "manager can change its lines."
                )
            )

    def action_open_scanned_pallet(self, code):
        """Ouvrir la ligne de la palette dont l'étiquette vient d'être scannée.

        Appelée par le widget de scan de la fiche mobile, sans rien écrire :
        ``code`` n'est qu'un critère de recherche, lu avec les droits de
        l'utilisateur. Une fiche validée ne se modifie plus : son scan est
        refusé ici, pour tout appelant, pas seulement par la vue qui masque
        le widget (tâche 525).
        """
        self.ensure_one()
        self.check_access("read")
        if self.state == "validated":
            raise UserError(
                _(
                    "Reception control %(control)s is validated: a scan no "
                    "longer opens its lines.",
                    control=self.name,
                )
            )
        code = code.strip() if isinstance(code, str) else ""
        return self._wms_pallet_lines_action(self._wms_scanned_pallet_lines(code))

    def _wms_scanned_pallet_lines(self, code):
        """Les lignes de cette fiche dont la palette porte ``code`` ; refus
        nommé sinon."""
        self.ensure_one()
        if not code:
            raise UserError(_("Scan a pallet label first."))
        pallet = self.env["wms.pallet"].search([("barcode", "=", code)], limit=1)
        if not pallet:
            raise UserError(_("No pallet carries the barcode %(code)s.", code=code))
        lines = self.env["wms.reception.control.line"].search(
            [("pallet_id", "=", pallet.id)]
        )
        own = lines.filtered(lambda line: line.control_id == self)
        if own:
            return own
        if lines:
            raise UserError(
                _(
                    "Pallet %(pallet)s is on the reception control %(other)s, "
                    "not on %(control)s.",
                    pallet=pallet.display_name,
                    other=", ".join(lines.control_id.mapped("name")),
                    control=self.name,
                )
            )
        raise UserError(
            _(
                "Pallet %(pallet)s is not on the reception control %(control)s.",
                pallet=pallet.display_name,
                control=self.name,
            )
        )

    def _wms_pallet_lines_action(self, lines):
        form = self.env.ref("wms_reception_control.wms_reception_control_line_form")
        action = {
            "type": "ir.actions.act_window",
            "name": lines.pallet_id.display_name,
            "res_model": lines._name,
            "target": "current",
        }
        if len(lines) == 1:
            action.update(res_id=lines.id, views=[(form.id, "form")])
        else:
            # Une palette multi-lots a une ligne par lot sur la fiche. Sans vue
            # liste du modèle, Odoo n'en afficherait que les identifiants.
            line_list = self.env.ref(
                "wms_reception_control.wms_reception_control_line_list"
            )
            action.update(
                domain=[("id", "in", lines.ids)],
                views=[(line_list.id, "list"), (form.id, "form")],
            )
        return action

    def _sync_gap_observation(self):
        """Upsert the single announced/physical discrepancy observation.

        Sans listing, rien n'est annoncé : seul l'écart interne à la fiche,
        quantité reçue contre cartons comptés, est relevé.
        """
        for control in self:
            quantity_gap = control._quantity_off_carton_message()
            if not control.listing_id:
                control.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
                ).write({"gap_observation": quantity_gap or False})
                continue
            listing_lines = control._wms_expected_listing_lines(
                control.listing_id.line_ids.filtered(
                    lambda line: line.state in ("valid", "imported")
                )
            )
            has_gap, announced_cartons, received_cartons = (
                control._get_listing_gap_metrics(listing_lines)
            )
            if not has_gap:
                control.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
                ).write({"gap_observation": False})
                continue
            message = _(
                "Écart annoncé / reçu : %(announced)s palettes et "
                "%(announced_cartons)s cartons annoncés ; %(received)s "
                "palettes et %(received_cartons)s cartons contrôlés "
                "(INV-059).",
                announced=control.announced_pallet_qty,
                announced_cartons=announced_cartons,
                received=control.received_pallet_qty,
                received_cartons=received_cartons,
            )
            if quantity_gap:
                message += " " + quantity_gap
            control.with_context(
                **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
            ).write({"gap_observation": message})

    def _wms_expected_listing_lines(self, listing_lines):
        """Les lignes du listing que la réception de cette fiche attend.

        Livraison en plusieurs fois : un reliquat n'attend que les palettes
        qui l'ont suivi (``stock.picking._create_backorder_picking``), pas
        celles déjà reçues par le premier camion. La réception d'origine
        attend tout le listing, comme avant.
        """
        self.ensure_one()
        listing = self.listing_id
        pallet_model = self.env["wms.pallet"]
        if (
            not self.picking_id
            or not listing.picking_id
            or listing.picking_id == self.picking_id
            or "picking_id" not in pallet_model._fields
        ):
            return listing_lines
        return listing_lines.filtered(
            lambda line: line.pallet_id.picking_id == self.picking_id
        )

    def _get_listing_gap_metrics(self, listing_lines):
        self.ensure_one()
        announced_cartons = sum(listing_lines.mapped("quantity"))
        received_cartons = sum(self.line_ids.mapped("carton_qty"))
        expected_pallets = listing_lines.filtered("pallet_id").pallet_id
        has_gap = (
            self.announced_pallet_qty != self.received_pallet_qty
            or announced_cartons != received_cartons
            or (
                bool(expected_pallets)
                and expected_pallets != self.line_ids.pallet_id
            )
            or self._quantities_by_product(listing_lines, "quantity")
            != self._quantities_by_product(self.line_ids, "carton_qty")
            or self._pallet_details_differ(listing_lines)
            or bool(self._quantity_off_carton_lines())
        )
        return has_gap, announced_cartons, received_cartons

    def _quantity_off_carton_lines(self):
        """Les lignes dans l'unité de l'article dont la quantité reçue
        s'écarte des cartons comptés.

        Dans l'unité de l'article, 1 unité = 1 carton (``_onchange_carton_qty``
        de la ligne) : la quantité entre en stock, les cartons vont à la
        palette. Saisie à part, une quantité qui s'en écarte est un écart.
        Dans une autre unité, la quantité se saisit librement.
        """
        self.ensure_one()
        return self.line_ids.filtered(
            lambda line: line.product_id
            and line.uom_id == line.product_id.uom_id
            and line.uom_id.compare(line.quantity, line.carton_qty)
        )

    def _quantity_off_carton_message(self):
        """Une phrase par ligne de ``_quantity_off_carton_lines``, palette
        nommée : l'observation montre chaque écart qu'elle relève."""
        self.ensure_one()
        return " ".join(
            _(
                "Palette %(pallet)s : quantité reçue %(quantity)s pour "
                "%(cartons)s cartons comptés, dans l'unité de l'article.",
                pallet=line.pallet_id.display_name,
                quantity=("%f" % line.quantity).rstrip("0").rstrip("."),
                cartons=line.carton_qty,
            )
            for line in self._quantity_off_carton_lines()
        )

    @staticmethod
    def _quantities_by_product(lines, quantity_field):
        quantities = {}
        for line in lines:
            quantities[line.product_id.id] = quantities.get(
                line.product_id.id, 0
            ) + line[quantity_field]
        return quantities

    @staticmethod
    def _lot_name(line):
        # Une ligne de listing importée ne nomme son lot que par ``lot_name`` :
        # le lot créé à la confirmation va à la palette, pas à la ligne.
        return (
            line.lot_id.name
            or ("lot_name" in line._fields and line.lot_name)
            or False
        )

    @classmethod
    def _cartons_by_lot(cls, lines, quantity_field):
        cartons = {}
        for line in lines:
            key = (line.product_id.id, cls._lot_name(line))
            cartons[key] = cartons.get(key, 0) + line[quantity_field]
        return cartons

    @api.model
    def _wms_announced_expiries(self, pallet, listing_lines):
        """The DLC announced for a pallet, lot by lot.

        A lot announced with one date takes its pallet lot's announcement
        (``announced_expiry_date``): the listing's date, or the one an
        existing lot kept. A lot announced with several dates keeps them all:
        contradictory file dates are a gap until counted, never settled in
        silence.
        """
        expiries = set()
        for lot_name, rows in listing_lines.grouped(self._lot_name).items():
            dates = set(rows.filtered("expiry_date").mapped("expiry_date"))
            if len(dates) <= 1:
                allocations = pallet.lot_line_ids.filtered(
                    lambda allocation, name=lot_name: allocation.announced_expiry_date
                    and (allocation.announced_lot_id.name or False) == name
                )
                dates = set(allocations.mapped("announced_expiry_date")) or dates
            expiries |= dates
        return expiries

    def _pallet_details_differ(self, listing_lines):
        self.ensure_one()
        # Palette par palette : une palette multi-lots a une ligne par lot.
        for pallet, lines in self.line_ids.grouped("pallet_id").items():
            announced = listing_lines.filtered(
                lambda listed, pallet=pallet: listed.pallet_id == pallet
            )
            if not announced:
                return True
            announced_lots = set(map(self._lot_name, announced)) - {False}
            announced_expiries = self._wms_announced_expiries(pallet, announced)
            if (
                sum(announced.mapped("quantity"))
                != sum(lines.mapped("carton_qty"))
                or set(announced.mapped("product_id").ids)
                != set(lines.product_id.ids)
                or (
                    announced_lots
                    and announced_lots != set(lines.lot_id.mapped("name"))
                )
                or (
                    announced_lots
                    and self._cartons_by_lot(announced, "quantity")
                    != self._cartons_by_lot(lines, "carton_qty")
                )
                or (
                    announced_expiries
                    and announced_expiries
                    != set(lines.filtered("expiry_date").mapped("expiry_date"))
                )
            ):
                return True
        return False

    def _recompute_reserves(self):
        """Dérive l'état de la fiche de ses lignes (INV-061).

        Tant qu'une ligne est ``non_conform``, la fiche reste au plus
        ``with_reserves`` : la validation définitive est bloquée (INV-061)
        jusqu'à traitement ou passage explicite en réserve.
        """
        for control in self:
            if control.state == "validated":
                continue
            lines = control.line_ids
            if not lines:
                control.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
                ).write({"state": "checking"})
                continue
            if lines.filtered(lambda line: line.line_status == "non_conform"):
                control.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
                ).write({"state": "with_reserves"})
                continue
            if lines.filtered(
                lambda line: (
                    line.line_status in ("to_complete", "with_reserve")
                )
            ):
                control.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
                ).write({"state": "with_reserves"})
                continue
            if control.gap_observation:
                control.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
                ).write({"state": "with_reserves"})
                continue
            control.with_context(
                **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
            ).write({"state": "checking"})

    def _mark_validated(self):
        """Finalize controls only after the stock picking reached ``done``."""
        self.filtered(
            lambda control: control.state != "validated"
        ).with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {"state": "validated"}
        )
