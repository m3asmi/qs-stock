# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La demande de sortie du client (TASK-082).

Le métier fait précéder le picking par une demande — « Le client transmet
généralement son listing J-1 ou J » — et la fait survivre au contrôle de
chargement. La demande est donc un objet distinct : un picking
brouillon modifié en préparation perdrait la trace de ce que le client a
réellement demandé, précisément la référence contre laquelle le chargé sera
comparé.

Trois invariants tiennent ce modèle :

* **INV-127** — une ligne ne peut porter que sur du stock dont le client de
  la demande est l'``Owner``. Le cloisonnement est une contrainte re-vérifiée
  à chaque étape (import, proposition, génération), jamais un filtre
  d'affichage : un filtre se contourne.
* **INV-128** — aucune ligne du fichier client n'est ignorée en silence.
* **INV-129** — le picking généré garde le lien vers sa demande, et
  réciproquement, y compris après validation.
"""

import logging
import math
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, LockError, UserError, ValidationError

from .security import (
    SERVER_GUARD_CONTEXT_KEY,
    has_server_guard,
    with_code_defaults,
    with_server_guard,
    without_defaults,
)

_logger = logging.getLogger(__name__)

# Champs dont la valeur est posée par un flux serveur : ni un formulaire ni
# un appel RPC ne doivent pouvoir les écrire directement.
_SERVER_FIELDS = {
    "state",
    "picking_id",
    "read_row_count",
    "blank_row_count",
    "filename",
    "raw_file",
}
# Champs métier gelés dès que la demande a produit un picking.
_FROZEN_FIELDS = {
    "owner_id",
    "partner_id",
    "requested_date",
    "wms_picking_strategy",
    "strategy_pallet_id",
    "company_id",
    "warehouse_id",
    "picker_id",
}


class WmsOutboundRequest(models.Model):
    _name = "wms.outbound.request"
    _description = "Outbound Client Request"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"
    _rec_name = "name"
    _check_company_auto = True

    name = fields.Char(
        required=True,
        readonly=True,
        copy=False,
        index=True,
        default=lambda self: _("New"),
    )
    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        index=True,
        tracking=True,
        help="Client propriétaire de la marchandise. C'est la clé de "
        "cloisonnement : la demande ne peut porter que sur son stock.",
    )
    partner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Delivery Address",
        help="Destinataire de la livraison. Distinct du propriétaire : un "
        "client peut faire livrer chez un tiers, cela ne transfère jamais la "
        "propriété de la marchandise.",
    )
    requested_date = fields.Date(
        string="Requested Date",
        default=fields.Date.context_today,
        tracking=True,
    )
    wms_picking_strategy = fields.Selection(
        selection=lambda self: self._selection_picking_strategy(),
        string="Stratégie de préparation",
        default="fefo",
        required=True,
        tracking=True,
        help="Mode transmis au bon de sortie généré. Le sélecteur appartient "
        "au bon de sortie; cette demande le renseigne, elle ne le "
        "redéfinit pas.",
    )
    strategy_pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Palette précise",
        help="Palette nommément désignée en mode « Palette précise ».",
        check_company=True,
    )
    filename = fields.Char(string="Filename", readonly=True)
    raw_file = fields.Binary(
        string="Source Document",
        readonly=True,
        attachment=True,
        help="Fichier client d'origine, conservé sur la demande : c'est la "
        "pièce contre laquelle le chargement sera comparé.",
    )
    import_datetime = fields.Datetime(string="Import Date/Time", readonly=True)
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Created By",
        default=lambda self: self.env.user,
        required=True,
        readonly=True,
    )
    picker_id = fields.Many2one(
        comodel_name="res.users",
        string="Stock Operator",
        domain=lambda self: [
            ("all_group_ids", "in", self.env.ref("stock.group_stock_user").id)
        ],
        tracking=True,
        copy=False,
        help="Operator responsible for the generated delivery. The request creator "
        "and the person generating the delivery remain separate.",
    )
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("proposed", "Proposed"),
            ("done", "Picking Generated"),
            ("cancel", "Cancelled"),
        ],
        default="draft",
        required=True,
        # Posé par le serveur seul (_SERVER_FIELDS) : sans readonly, le
        # formulaire envoie state='draft' à la création et la garde la refuse.
        readonly=True,
        index=True,
        tracking=True,
    )
    line_ids = fields.One2many(
        comodel_name="wms.outbound.request.line",
        inverse_name="request_id",
        string="Lines",
    )
    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Generated Picking",
        readonly=True,
        copy=False,
        index=True,
        check_company=True,
    )
    # Pour la vue seule : le bouton de modification urgente se cache quand le
    # bon est clos, comme _wms_check_urgent_change_allowed le refuse.
    picking_state = fields.Selection(
        related="picking_id.state",
        string="Picking Status",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self.env.company,
        required=True,
        index=True,
    )
    is_3pl_company = fields.Boolean(related="company_id.wms_3pl")
    # Audit, point 7 (décision du 26 octobre 2026) : avec deux entrepôts, la
    # sortie partait toujours du premier. Vide sur une demande antérieure :
    # l'unique entrepôt de la société la sert (_wms_warehouse).
    warehouse_id = fields.Many2one(
        comodel_name="stock.warehouse",
        string="Warehouse",
        compute="_compute_warehouse_id",
        store=True,
        readonly=False,
        precompute=True,
        index=True,
        tracking=True,
        check_company=True,
        help="Entrepôt d'où part la sortie : seules ses palettes sont "
        "proposées, et le bon prend son type d'opération sortant.",
    )
    urgent_change_ids = fields.One2many(
        comodel_name="wms.outbound.change",
        inverse_name="request_id",
        string="Urgent Changes",
        readonly=True,
    )

    # ── Rapport d'import (INV-128) ───────────────────────────────────────
    read_row_count = fields.Integer(string="Rows Read", readonly=True)
    blank_row_count = fields.Integer(
        string="Blank Rows",
        readonly=True,
        help="Lignes entièrement vides du fichier. Comptées plutôt "
        "qu'ignorées : rien du fichier client ne disparaît en silence.",
    )
    accepted_count = fields.Integer(compute="_compute_report_counters", store=True)
    rejected_count = fields.Integer(compute="_compute_report_counters", store=True)
    partial_count = fields.Integer(compute="_compute_report_counters", store=True)
    missing_data_count = fields.Integer(compute="_compute_report_counters", store=True)
    duplicate_count = fields.Integer(compute="_compute_report_counters", store=True)
    unknown_product_count = fields.Integer(
        compute="_compute_report_counters", store=True
    )
    unavailable_count = fields.Integer(compute="_compute_report_counters", store=True)
    owner_mismatch_count = fields.Integer(
        compute="_compute_report_counters", store=True
    )
    invalid_unit_count = fields.Integer(compute="_compute_report_counters", store=True)
    import_report = fields.Text(
        string="Import Report", compute="_compute_import_report"
    )
    proposed_location_ids = fields.Many2many(
        comodel_name="stock.location",
        string="Proposed Locations",
        compute="_compute_proposed_location_ids",
    )

    _name_uniq = models.Constraint(
        "unique(name)",
        "An outbound request reference must be unique.",
    )

    # ------------------------------------------------------------------
    # Sélecteur de stratégie — emprunté, jamais redéfini
    # ------------------------------------------------------------------
    @api.model
    def _selection_picking_strategy(self):
        """Reprendre la liste de TASK-081 plutôt que la recopier.

        Une seconde liste divergerait au premier mode de préparation ajouté ;
        ici la demande ne peut proposer que ce que le bon de sortie sait exécuter.
        """
        return self.env["stock.picking"]._fields["wms_picking_strategy"].selection

    # ------------------------------------------------------------------
    # Frontière d'écriture
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if _SERVER_FIELDS.intersection(vals) and not has_server_guard(self):
                raise AccessError(
                    _("Outbound request state and import results are server-managed.")
                )
            company = self.env["res.company"].browse(
                vals.get("company_id") or self.env.company.id
            )
            if company not in self.env.companies:
                raise AccessError(
                    _("You cannot create an outbound request for another company.")
                )
            picker_id = vals.get("picker_id")
            if "picker_id" not in vals:
                picker_id = self.default_get(["picker_id"]).get("picker_id")
            self._wms_check_picker(picker_id, company)
            if not vals.get("name") or vals["name"] == _("New"):
                vals["name"] = (
                    self.env["ir.sequence"].next_by_code("wms.outbound.request")
                    or _("New")
                )
        if has_server_guard(self):
            return super().create(vals_list)
        # La garde ne lit que les valeurs : un ``default_<champ>`` du contexte
        # de l'appelant ou un ``ir.default`` poserait sinon un champ serveur
        # dans ``super()``.
        return super(
            WmsOutboundRequest, without_defaults(self, _SERVER_FIELDS)
        ).create(with_code_defaults(self, vals_list, _SERVER_FIELDS))

    def write(self, vals):
        if _SERVER_FIELDS.intersection(vals) and not has_server_guard(self):
            raise AccessError(
                _("Outbound request transitions are server-managed.")
            )
        if _FROZEN_FIELDS.intersection(vals) and self.filtered(
            lambda request: request.state in ("done", "cancel")
        ):
            raise AccessError(
                _(
                    "A request that already produced a picking can no longer be "
                    "altered — it is the reference the loading control compares to."
                )
            )
        if "owner_id" in vals:
            self._wms_check_owner_change(vals["owner_id"])
        if "company_id" in vals:
            self._wms_check_company_change(vals["company_id"])
        newly_placed = self.browse()
        if "warehouse_id" in vals:
            self._wms_check_warehouse_change(vals["warehouse_id"])
            if vals["warehouse_id"]:
                newly_placed = self.filtered(
                    lambda request: not request.warehouse_id and request.line_ids
                )
        if "company_id" in vals and self.env["res.company"].browse(
            vals["company_id"]
        ) not in self.env.companies:
            raise AccessError(
                _("You cannot move an outbound request to another company.")
            )
        if "picker_id" in vals or "company_id" in vals:
            for request in self:
                request._wms_check_picker(
                    vals.get("picker_id", request.picker_id.id),
                    self.env["res.company"].browse(
                        vals.get("company_id", request.company_id.id)
                    ),
                )
        result = super().write(vals)
        # Après l'écriture, comme une contrainte : le refus annule la transaction.
        newly_placed._wms_check_lines_fit_warehouse()
        return result

    def _wms_check_picker(self, picker_id, company):
        """Check assignment before any request or delivery is written."""
        if not picker_id:
            return
        group_xmlid = (
            "wms_security.group_cariste" if company.wms_3pl else "stock.group_stock_user"
        )
        eligible = self.env["res.users"].search(
            [
                ("id", "=", picker_id),
                ("active", "=", True),
                ("share", "=", False),
                ("company_ids", "in", [company.id]),
                ("all_group_ids", "in", [self.env.ref(group_xmlid).id]),
            ],
            limit=1,
        )
        if not eligible:
            raise ValidationError(
                _("Choose an active internal stock operator allowed in the delivery company.")
            )

    def _wms_check_owner_change(self, owner_id):
        """Le client d'une demande est gelé dès qu'elle porte des lignes.

        Chaque ligne a été qualifiée contre le stock de ce client (INV-127) :
        changer de client ensuite ferait générer un bon du nouveau client à
        partir de lignes vérifiées contre l'ancien. Un autre client est une
        autre demande, comme pour la modification urgente.
        """
        locked = self.filtered(
            lambda request: request.line_ids and request.owner_id.id != owner_id
        )
        if locked:
            raise UserError(
                _(
                    "The client of request %s can no longer change: its lines were "
                    "checked against this client's stock. Cancel it and create a "
                    "new request for the other client.",
                    ", ".join(locked.mapped("name")),
                )
            )

    def _wms_check_company_change(self, company_id):
        """La société d'une demande est gelée dès qu'elle porte des lignes.

        Les lignes ont été qualifiées contre le stock de cette société (zones
        et palettes de son entrepôt) : en changer ferait générer le bon dans
        une autre société à partir de lignes vérifiées dans l'ancienne.
        """
        locked = self.filtered(
            lambda request: request.line_ids and request.company_id.id != company_id
        )
        if locked:
            raise UserError(
                _(
                    "The company of request %s can no longer change: its lines were "
                    "checked against this company's stock. Cancel it and create a "
                    "new request in the other company.",
                    ", ".join(locked.mapped("name")),
                )
            )

    def _wms_check_warehouse_change(self, warehouse_id):
        """L'entrepôt choisi est gelé dès que la demande a des lignes ou a quitté
        le brouillon (revue de la tâche 340).

        Lignes et palettes proposées ont été qualifiées contre son stock : en
        changer laisserait des quantités et une proposition d'un autre entrepôt.
        Une demande antérieure au champ, sans entrepôt, le reçoit une fois.
        """
        locked = self.filtered(
            lambda request: request.warehouse_id
            and request.warehouse_id.id != warehouse_id
            and (request.line_ids or request.state != "draft")
        )
        if locked:
            raise UserError(
                _(
                    "The warehouse of request %s can no longer change: its lines "
                    "were checked against this warehouse's stock. Cancel it and "
                    "create a new request from the other warehouse.",
                    ", ".join(locked.mapped("name")),
                )
            )

    def _wms_check_lines_fit_warehouse(self):
        """Une demande antérieure reçoit son entrepôt : ses lignes doivent y tenir.

        Elles ont été qualifiées sur le stock de toute la société (revue de la
        tâche 340, second tour). Même décompte que l'import, lignes servies dans
        leur ordre ; aucune quantité n'est réduite en silence : le choix est
        refusé et nomme les lignes qui dépassent.
        """
        importer = self.env["wms.outbound.request.import"]
        for request in self:
            committed_product, committed_lot, cache = {}, {}, {}
            excess = []
            for line in request._wms_change_lines().sorted("sequence"):
                product, lot = line.product_id, line.lot_id
                available = importer._remaining_available(
                    request, product, lot, committed_product, committed_lot, cache
                )
                if line.quantity > available:
                    excess.append(
                        _(
                            "line %(sequence)s (%(product)s): %(asked)s cartons "
                            "asked, %(available)s available",
                            sequence=line.sequence,
                            product=product.default_code or product.display_name,
                            asked=line.quantity,
                            available=available,
                        )
                    )
                committed_product[product.id] = (
                    committed_product.get(product.id, 0) + line.quantity
                )
                if lot:
                    key = (product.id, lot.id)
                    committed_lot[key] = committed_lot.get(key, 0) + line.quantity
            if excess:
                raise UserError(
                    _(
                        "Warehouse %(warehouse)s cannot serve request %(name)s: "
                        "%(lines)s. Choose another warehouse, or cancel the "
                        "request and create a new one.",
                        warehouse=request.warehouse_id.display_name,
                        name=request.name,
                        lines="; ".join(excess),
                    )
                )

    # ------------------------------------------------------------------
    # Contrôles
    # ------------------------------------------------------------------
    @api.constrains("wms_picking_strategy", "strategy_pallet_id", "owner_id")
    def _check_strategy_pallet(self):
        """Une palette précise appartenant à un autre client est refusée.

        Même règle que ``wms_picking_strategy`` sur le bon de sortie, posée
        ici pour que le refus arrive au moment du choix, et non plus tard à
        la réservation : INV-127 est une contrainte, pas un filtre.
        """
        for request in self:
            if request.wms_picking_strategy != "palette_precise":
                continue
            pallet = request.strategy_pallet_id
            if not pallet:
                raise ValidationError(
                    _(
                        "Mode « Palette précise » : aucune palette n'est "
                        "désignée sur la demande %s.",
                        request.name,
                    )
                )
            if pallet.owner_id != request.owner_id:
                raise ValidationError(
                    _(
                        "La palette %(pallet)s appartient à %(pallet_owner)s, "
                        "pas à %(owner)s : une demande ne peut jamais porter "
                        "sur la marchandise d'un autre client.",
                        pallet=pallet.name,
                        pallet_owner=pallet.owner_id.display_name,
                        owner=request.owner_id.display_name,
                    )
                )

    # ------------------------------------------------------------------
    # Rapport
    # ------------------------------------------------------------------
    @api.depends("line_ids.state", "line_ids.rejection_reason", "line_ids.is_partial")
    def _compute_report_counters(self):
        for request in self:
            lines = request.line_ids
            accepted = lines.filtered(lambda line: line.state == "accepted")
            rejected = lines.filtered(lambda line: line.state == "rejected")
            request.accepted_count = len(accepted)
            request.rejected_count = len(rejected)
            request.partial_count = len(accepted.filtered("is_partial"))
            request.missing_data_count = request._count_reason(rejected, "missing:")
            request.duplicate_count = request._count_reason(rejected, "duplicate:")
            request.unknown_product_count = request._count_reason(
                rejected, "unknown_product:"
            )
            request.unavailable_count = request._count_reason(rejected, "unavailable:")
            request.owner_mismatch_count = request._count_reason(
                rejected, "owner_mismatch:"
            )
            request.invalid_unit_count = request._count_reason(rejected, "unit:")

    @api.model
    def _count_reason(self, lines, prefix):
        return len(
            lines.filtered(
                lambda line: (line.rejection_reason or "").startswith(prefix)
            )
        )

    @api.depends(
        "read_row_count",
        "blank_row_count",
        "line_ids.state",
        "line_ids.rejection_reason",
        "line_ids.is_partial",
    )
    def _compute_import_report(self):
        """Rapport lisible — la contrepartie textuelle des compteurs.

        INV-128 : chaque ligne rejetée y figure, nommée par son numéro de
        ligne dans le fichier et par son motif. Un import qui créerait les
        lignes exploitables sans rendre compte des autres laisserait le
        client croire sa demande complète.
        """
        for request in self:
            header = [
                _("Rows read: %s", request.read_row_count),
                _("Blank rows skipped: %s", request.blank_row_count),
                _(
                    "Accepted: %(accepted)s (partial: %(partial)s)",
                    accepted=request.accepted_count,
                    partial=request.partial_count,
                ),
                _("Rejected: %s", request.rejected_count),
                _("  missing data: %s", request.missing_data_count),
                _("  duplicates: %s", request.duplicate_count),
                _("  unknown article: %s", request.unknown_product_count),
                _("  unavailable for this owner: %s", request.unavailable_count),
                _("  owner mismatch: %s", request.owner_mismatch_count),
                _("  unusable unit: %s", request.invalid_unit_count),
            ]
            details = [
                line._report_entry()
                for line in request.line_ids
                if line.state == "rejected" or line.is_partial
            ]
            request.import_report = "\n".join(header + [""] + details)

    @api.depends("company_id")
    def _compute_warehouse_id(self):
        """L'unique entrepôt de la société ; rien à deviner s'il y en a plusieurs."""
        for request in self:
            if request.warehouse_id.company_id == request.company_id:
                request.warehouse_id = request.warehouse_id
            else:
                request.warehouse_id = self._wms_single_warehouse(request.company_id)

    @api.model
    def _wms_single_warehouse(self, company):
        warehouses = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=2
        )
        return warehouses if len(warehouses) == 1 else warehouses.browse()

    @api.depends("line_ids.proposed_location_ids")
    def _compute_proposed_location_ids(self):
        for request in self:
            request.proposed_location_ids = request.line_ids.mapped(
                "proposed_location_ids"
            )

    # ------------------------------------------------------------------
    # Disponibilité par propriétaire (INV-127)
    # ------------------------------------------------------------------
    def _wms_owner_pallets(self, product, lot=None):
        """Palettes servables pour cette demande, et elles seules.

        Le calcul appartient à ``_wms_stock_pallets``, qui ne dépend d'aucune
        demande : le bon de sortie le reprend pour son solde de stock. La
        demande n'y ajoute que son contexte — son client, sa société, son
        entrepôt de départ, et son propre bon, dont la réservation lui reste
        acquise.
        """
        self.ensure_one()
        # Audit, point 7 : seul le stock de l'entrepôt de départ. Sans entrepôt
        # dans une société qui en a plusieurs, toute disponibilité est refusée
        # (import, ajout de ligne, modification urgente, proposition).
        warehouse = self._wms_required_warehouse()
        return self._wms_stock_pallets(
            self.owner_id, self.company_id, warehouse, product, lot, self.picking_id
        )

    def _wms_has_foreign_quant_owner(self, pallet):
        self.ensure_one()
        return self._wms_pallet_has_foreign_owner(pallet, self.owner_id)

    @api.model
    def _wms_pallet_available(self, pallet, lot=None):
        """Cartons disponibles sur une palette pour cette demande, hors
        réservation de son propre bon (voir ``_wms_stock_pallet_available``)."""
        return self._wms_stock_pallet_available(pallet, lot, self.picking_id)

    @api.model
    def _wms_reserved_by_others(self, pallet, lot=None):
        """Cartons de la palette réservés par un autre bon que le sien."""
        return self._wms_stock_reserved_elsewhere(pallet, lot, self.picking_id)

    def _wms_available_cartons(self, product, lot=None):
        self.ensure_one()
        return sum(
            self._wms_pallet_available(pallet, lot)
            for pallet in self._wms_owner_pallets(product, lot)
        )

    # ------------------------------------------------------------------
    # Disponible d'un propriétaire, sans demande de sortie
    # ------------------------------------------------------------------
    @api.model
    def _wms_stock_pallet_domain(self, owner, company, warehouse, product):
        """Les palettes rangées d'un client, pour un article, dans une société
        et, quand il est connu, un entrepôt."""
        domain = [
            ("owner_id", "=", owner.id),
            ("product_id", "=", product.id),
            ("company_id", "=", company.id),
            ("state", "=", "stored"),
            # Décision du 11 octobre 2026 : une palette en quarantaine
            # n'est servie à aucune sortie.
            ("wms_quarantined", "=", False),
            ("residual_carton_qty", ">", 0),
        ]
        if warehouse:
            domain.append(("location_id", "child_of", warehouse.view_location_id.id))
        return domain

    @api.model
    def _wms_stock_pallets(
        self, owner, company, warehouse, product, lot=None, exclude_picking=None
    ):
        """Palettes servables d'un client, et elles seules.

        Deux garde-fous plutôt qu'un :

        1. ``wms.pallet.owner_id`` — la ségrégation métier par client, celle que
           ``wms_picking_strategy`` applique aussi à la réservation.
        2. ``stock.quant.owner_id`` — la consignation native d'Odoo. Ce dépôt
           ne la synchronise pas avec la palette ; quand elle est pourtant
           renseignée et qu'elle désigne un autre client, la palette est
           écartée. Deux vérités qui divergent sur la propriété d'une
           marchandise, c'est le cas où l'on ne sert pas.

        Avec un lot, seules les palettes où il reste disponible, hors
        réservations de ``exclude_picking``.
        """
        pallets = self.env["wms.pallet"].search(
            self._wms_stock_pallet_domain(owner, company, warehouse, product)
        )
        pallets = pallets.filtered(
            lambda pallet: not self._wms_pallet_has_foreign_owner(pallet, owner)
        )
        if lot:
            pallets = pallets.filtered(
                lambda pallet: self._wms_stock_pallet_available(
                    pallet, lot, exclude_picking
                )
                > 0
            )
        return pallets

    @api.model
    def _wms_pallet_has_foreign_owner(self, pallet, owner):
        package = pallet.package_id
        if not package:
            return False
        return any(
            quant.owner_id and quant.owner_id != owner for quant in package.quant_ids
        )

    @api.model
    def _wms_stock_pallet_available(self, pallet, lot=None, exclude_picking=None):
        """Cartons disponibles sur une palette, éventuellement pour un lot.

        Le reste physique moins ce que les autres sorties y réservent déjà
        (audit logistics, point 4) : sans cela, deux demandes acceptaient
        chacune toute la palette. La réservation de ``exclude_picking`` lui
        reste acquise, pour qu'une modification urgente la retrouve.
        """
        if lot:
            lot_lines = pallet.lot_line_ids.filtered(lambda line: line.lot_id == lot)
            residual = sum(lot_lines.mapped("residual_carton_qty"))
        else:
            residual = pallet.residual_carton_qty
        reserved = self._wms_stock_reserved_elsewhere(pallet, lot, exclude_picking)
        return max(residual - reserved, 0)

    @api.model
    def _wms_stock_reserved_elsewhere(self, pallet, lot=None, exclude_picking=None):
        """Cartons de la palette réservés par un autre bon que ``exclude_picking``."""
        if not pallet.package_id:
            return 0
        domain = [
            ("package_id", "=", pallet.package_id.id),
            ("product_id", "=", pallet.product_id.id),
            ("location_id.usage", "=", "internal"),
            ("state", "not in", ("done", "cancel")),
        ]
        if lot:
            domain.append(("lot_id", "=", lot.id))
        if exclude_picking:
            domain.append(("picking_id", "!=", exclude_picking.id))
        lines = self.env["stock.move.line"].search(domain)
        reserved = pallet.product_id.uom_id.round(
            sum(lines.mapped("quantity_product_uom"))
        )
        # Un carton entamé par une réservation n'est plus un carton entier
        # disponible : arrondi au carton supérieur.
        return math.ceil(reserved)

    @api.model
    def _wms_stock_availability(
        self, owner, company, warehouse, product, lot=None, exclude_picking=None
    ):
        """(cartons disponibles, palettes qui en portent) d'un client.

        Une palette compte dès qu'elle offre un carton, entamée ou non.
        """
        cartons = pallet_count = 0
        for pallet in self._wms_stock_pallets(
            owner, company, warehouse, product, lot, exclude_picking
        ):
            available = self._wms_stock_pallet_available(pallet, lot, exclude_picking)
            if available > 0:
                cartons += available
                pallet_count += 1
        return cartons, pallet_count

    # ------------------------------------------------------------------
    # Proposition de palettes — l'ordre appartient à TASK-081
    # ------------------------------------------------------------------
    def _wms_probe_move(self, product):
        """Mouvement en mémoire servant de porte d'entrée à TASK-081.

        Les ordres de sélection (FEFO, palette entamée) vivent sur
        ``stock.move`` dans ``wms_picking_strategy``. Plutôt que de les
        recopier — deux règles de sélection finiraient par diverger, et le
        coordinateur préparerait autre chose que ce que la réservation
        servira — on leur présente un mouvement non persisté portant le même
        propriétaire et le même mode. Aucune écriture, aucun effet de bord.
        """
        self.ensure_one()
        picking = self.env["stock.picking"].new(
            {
                "owner_id": self.owner_id.id,
                "partner_id": (self.partner_id or self.owner_id).id,
                "wms_picking_strategy": self.wms_picking_strategy,
                "wms_picking_strategy_pallet_id": self.strategy_pallet_id.id,
            }
        )
        return self.env["stock.move"].new(
            {"product_id": product.id, "picking_id": picking}
        )

    def _wms_strategy_candidates(self, line):
        """Palettes proposées pour une ligne, dans l'ordre de la stratégie."""
        self.ensure_one()
        product = line.product_id
        lot = line.lot_id
        mode = self.wms_picking_strategy
        if mode == "palette_precise":
            candidates = self.strategy_pallet_id.filtered(
                lambda pallet: pallet.product_id == product
            )
        elif mode == "palette_entamee":
            candidates = self._wms_probe_move(product)._wms_open_pallet_candidates()
        elif mode in ("fefo", "lot_impose"):
            # « Lot imposé » restreint l'ensemble, pas l'ordre : la
            # restriction au lot est portée par l'intersection ci-dessous.
            candidates = self._wms_probe_move(product)._wms_fefo_pallet_candidates()
        else:
            # « fifo » et « article » : TASK-081 laisse expressément la
            # réservation au tri natif d'Odoo (ordre d'entrée). Le pendant
            # côté palette est la date de réception ; aucune règle nouvelle.
            candidates = self._wms_owner_pallets(product, lot).sorted(
                key=lambda pallet: (pallet.reception_datetime, pallet.id)
            )
        # INV-127 : la proposition est re-vérifiée contre le stock du client,
        # même quand elle vient d'un module qui filtre déjà par propriétaire.
        allowed = self._wms_owner_pallets(product, lot)
        return candidates.filtered(lambda pallet: pallet in allowed)

    def _wms_line_candidates(self, line):
        """La palette imposée de la ligne si le client la sert encore, sinon
        les palettes de la stratégie. Une palette imposée n'est jamais
        remplacée : prise ailleurs, elle ne laisse aucune proposition."""
        self.ensure_one()
        if not line.pallet_id:
            return self._wms_strategy_candidates(line)
        allowed = self._wms_owner_pallets(line.product_id, line.lot_id)
        return line.pallet_id.filtered(lambda pallet: pallet in allowed)

    def _wms_check_imposed_pallets_fit_strategy(self, lines):
        """« Palette précise » et palette imposée d'une ligne du même article
        doivent être la même palette : l'une ou l'autre serait trahie."""
        self.ensure_one()
        precise = self.strategy_pallet_id
        if self.wms_picking_strategy != "palette_precise" or not precise:
            return
        for line in lines:
            pallet = line.pallet_id
            if pallet and line.product_id == precise.product_id and pallet != precise:
                raise UserError(
                    _(
                        "Request %(name)s names the precise pallet %(precise)s, "
                        "while its line %(sequence)s imposes the pallet "
                        "%(pallet)s for the same article: choose one of the two.",
                        name=self.name,
                        precise=precise.name,
                        sequence=line.sequence,
                        pallet=pallet.name,
                    )
                )

    def _wms_state_label(self):
        """L'état tel que l'utilisateur le lit, dans sa langue, pour un message."""
        self.ensure_one()
        labels = dict(self._fields["state"]._description_selection(self.env))
        return labels[self.state]

    def action_propose_pallets(self):
        for request in self:
            request._propose_pallets()
        return True

    def _propose_pallets(self):
        self.ensure_one()
        if self.state not in ("draft", "proposed"):
            raise UserError(
                _(
                    "Request %(name)s can no longer be proposed: "
                    "its state is %(state)s.",
                    name=self.name,
                    state=self._wms_state_label(),
                )
            )
        self._wms_required_warehouse()
        accepted = self.line_ids.filtered(lambda line: line.state == "accepted")
        if not accepted and self.state == "draft":
            # Passée en « Proposée » sans ligne acceptée, la demande ne pourrait
            # plus recevoir de ligne et sa génération serait refusée : une
            # impasse (relevé client du 29 octobre 2026).
            raise UserError(
                _("Request %s has no accepted line: nothing to propose.", self.name)
            )
        self._wms_check_imposed_pallets_fit_strategy(accepted)
        for line in accepted:
            chosen = self.env["wms.pallet"]
            remaining = line.quantity
            for pallet in self._wms_line_candidates(line):
                if remaining <= 0:
                    break
                available = self._wms_pallet_available(pallet, line.lot_id)
                if available <= 0:
                    continue
                chosen |= pallet
                remaining -= min(remaining, available)
            with_server_guard(line).write(
                {"proposed_pallet_ids": [fields.Command.set(chosen.ids)]}
            )
        if self.state == "draft":
            with_server_guard(self).write({"state": "proposed"})
        return True

    # ------------------------------------------------------------------
    # Génération du picking (INV-129)
    # ------------------------------------------------------------------
    def _wms_warehouse(self):
        """L'entrepôt de départ : celui de la demande, sinon celui de son bon,
        sinon l'unique de la société.

        Une demande créée avant le champ n'en porte pas : générée, son bon dit
        d'où elle part (et elle ne peut plus recevoir d'entrepôt) ; sinon, dans
        une société à un seul entrepôt, elle part de celui-là comme avant.
        """
        self.ensure_one()
        return (
            self.warehouse_id
            or self.picking_id.picking_type_id.warehouse_id
            or self._wms_single_warehouse(self.company_id)
        )

    def _wms_required_warehouse(self):
        self.ensure_one()
        warehouse = self._wms_warehouse()
        if not warehouse and self.env["stock.warehouse"].search_count(
            [("company_id", "=", self.company_id.id)], limit=2
        ) > 1:
            raise UserError(
                _(
                    "Choose the warehouse of request %(name)s: company "
                    "%(company)s has several warehouses.",
                    name=self.name,
                    company=self.company_id.display_name,
                )
            )
        return warehouse

    def _wms_out_picking_type(self):
        self.ensure_one()
        company = self.company_id
        warehouse = self._wms_required_warehouse()
        picking_type = warehouse.out_type_id if warehouse else False
        if not picking_type or picking_type.company_id != company:
            raise UserError(
                _(
                    "No outgoing picking type found for company %s. Configure a "
                    "warehouse before generating a delivery.",
                    company.display_name,
                )
            )
        return picking_type

    def _wms_lock_for_edit(self):
        """Verrouiller la demande le temps d'une saisie, ou dire pourquoi.

        Ajout manuel, import et génération du bon lisent les mêmes
        engagements : le second arrivé est refusé. ``lock_for_update`` le dit
        par « Cannot grab a lock on records », que l'utilisateur ne peut pas
        lire ; il reçoit à la place ce qui se passe et quoi faire.
        """
        try:
            self.lock_for_update()
        except LockError as error:
            raise LockError(
                _(
                    "Outbound request %s is being modified by another user. "
                    "Please try again in a moment.",
                    ", ".join(self.mapped("name")),
                )
            ) from error
        self.invalidate_recordset()

    def action_generate_picking(self):
        """Generate a delivery for direct server callers without a picker choice."""
        return self._wms_generate_picking()

    def _wms_generate_picking(self, previous_picking=None):
        """Créer le bon de sortie de la demande et garder le lien (INV-129).

        Retourne le picking créé — l'ouverture est le rôle de
        ``action_generate_picking_and_open``, appelée par le bouton.
        """
        self.ensure_one()
        # Le verrou de l'ajout manuel et de l'import : aucune ligne ne naît
        # pendant que le bon de sortie se compose.
        self._wms_lock_for_edit()
        if self.state in ("done", "cancel"):
            raise UserError(
                _("Request %s has already been closed (%s).", self.name, self._wms_state_label())
            )
        if self.picking_id:
            raise UserError(
                _(
                    "Request %(name)s already generated the picking %(picking)s.",
                    name=self.name,
                    picking=self.picking_id.name,
                )
            )
        self._wms_check_picker(self.picker_id.id, self.company_id)
        lines = self.line_ids.filtered(
            lambda line: line.state == "accepted" and line.quantity > 0
        )
        if not lines:
            raise UserError(
                _("Request %s has no servable line: nothing to prepare.", self.name)
            )
        # Décision (b) du 17/11 : une variante sans référence interne ne sert
        # pas (CDC v3 §12.1), même sur une ligne acceptée avant ; refus avant
        # toute création, une fois pour la demande.
        missing = lines.product_id._wms_missing_reference_for_use(self.company_id)
        if missing:
            raise UserError(
                _(
                    "Request %(name)s uses articles without an internal reference: "
                    "%(products)s. Set their internal reference on the article first.",
                    name=self.name,
                    products=", ".join(missing.mapped("display_name")),
                )
            )
        # La préparation proposée précède toujours le picking : générer sans
        # proposition laisserait le coordinateur sans liste d'emplacements.
        self._propose_pallets()
        picking_type = self._wms_out_picking_type()
        responsible_user = self.picker_id or (
            previous_picking.user_id if previous_picking else False
        )
        picking = (
            with_server_guard(self.env["stock.picking"].with_company(self.company_id))
            .create(self._wms_picking_vals(picking_type, responsible_user))
            .with_context(**{SERVER_GUARD_CONTEXT_KEY: None})
        )
        move_model = self.env["stock.move"].with_company(self.company_id)
        for line in lines:
            move = move_model.create(self._wms_move_vals(line, picking, picking_type))
            with_server_guard(line).write({"move_id": move.id})
        picking.action_confirm()
        with_server_guard(self).write({"state": "done", "picking_id": picking.id})
        _logger.info(
            "outbound request %s generated picking %s (%d line(s))",
            self.name,
            picking.name,
            len(lines),
        )
        return picking

    def action_generate_picking_and_open(self):
        self.ensure_one()
        if self.company_id.wms_3pl and not self.picker_id:
            raise UserError(_("Choose the stock operator before generating the delivery."))
        picking = self.action_generate_picking()
        return {
            "type": "ir.actions.act_window",
            "res_model": "stock.picking",
            "res_id": picking.id,
            "view_mode": "form",
            "target": "current",
        }

    def _wms_picking_vals(self, picking_type, responsible_user=None):
        self.ensure_one()
        vals = {
            "picking_type_id": picking_type.id,
            # ``partner_id`` est l'adresse de livraison ; ``owner_id`` est le
            # propriétaire de la marchandise. Les confondre ferait sortir le
            # stock du mauvais client (UAT-02).
            "partner_id": (self.partner_id or self.owner_id).id,
            "owner_id": self.owner_id.id,
            "origin": self.name,
            "company_id": self.company_id.id,
            **({"user_id": responsible_user.id} if responsible_user else {}),
            "wms_picking_strategy": self.wms_picking_strategy,
            "wms_picking_strategy_pallet_id": self.strategy_pallet_id.id,
            "wms_outbound_request_id": self.id,
        }
        if self.requested_date:
            vals["scheduled_date"] = self._wms_requested_datetime()
        return vals

    def _wms_requested_datetime(self):
        """Le début du jour demandé, en UTC naïf comme Odoo stocke ses dates.

        Le jour se lit dans le fuseau de la société (son partenaire), puis
        celui de l'utilisateur, puis UTC. Minuit UTC datait de la veille le bon
        d'une société à l'ouest de Greenwich.
        """
        self.ensure_one()
        tz_name = self.company_id.partner_id.tz or self.env.user.tz or "UTC"
        local = datetime.combine(self.requested_date, time.min, tzinfo=ZoneInfo(tz_name))
        return local.astimezone(UTC).replace(tzinfo=None)

    def _wms_move_vals(self, line, picking, picking_type):
        self.ensure_one()
        # ``stock.move.name`` n'existe plus depuis Odoo 19, et l'unité
        # (``uom_id``, ``product_uom`` en 19.0) est calculée depuis l'article —
        # ne rien passer ici évite les deux pièges.
        vals = {
            "picking_id": picking.id,
            "picking_type_id": picking_type.id,
            "product_id": line.product_id.id,
            "product_uom_qty": line.quantity,
            "location_id": picking.location_id.id,
            "location_dest_id": picking.location_dest_id.id,
            "company_id": self.company_id.id,
            "partner_id": (self.partner_id or self.owner_id).id,
        }
        if self.requested_date:
            # Odoo planifie le bon au plus tôt de ses mouvements : sans date,
            # chacun prend l'heure de la génération, qui remplace le jour
            # demandé par le client sur le bon.
            vals["date"] = self._wms_requested_datetime()
        if line.lot_id:
            # Le lot nommé par le client est opposable : ``stock_restrict_lot``
            # le tient sur toute la chaîne de réservation, et TASK-081 refuse
            # explicitement un lot imposé indisponible.
            vals["restrict_lot_id"] = line.lot_id.id
        if line.pallet_id:
            # La palette nommée par le client : la réservation ne prend que
            # dans son colis, sans stratégie ni complément (wms_picking_strategy).
            vals["wms_restrict_pallet_id"] = line.pallet_id.id
        return vals

    def action_cancel(self):
        for request in self:
            if request.state == "done":
                raise UserError(
                    _(
                        "Request %s already produced a picking and cannot be cancelled.",
                        request.name,
                    )
                )
            with_server_guard(request).write({"state": "cancel"})
        return True

    def _wms_reset_after_picking_cancel(self, picking):
        """Le bon de la demande annulé, la demande revient en brouillon sans bon.

        Décision de l'exploitant du 11 octobre 2026 : de là elle se régénère ou
        s'annule. Méthode unique de l'annulation native du bon et de la
        modification urgente. Seul le bon de la demande compte : un reliquat ou
        un bon déjà remplacé ne la touche pas. Un bon annulé n'a rien livré
        (une sortie validée, même en partie, est ``done``) : la demande d'un bon
        qui a livré ne revient jamais en brouillon. Sans effet une seconde fois.
        """
        for request in self:
            if (
                request.state != "done"
                or request.picking_id != picking
                or picking.state != "cancel"
            ):
                continue
            with_server_guard(request).write({"state": "draft", "picking_id": False})
            # Une modification urgente encore attendue portait sur ce bon :
            # elle tombe, sinon elle écraserait plus tard les valeurs nouvelles.
            request.urgent_change_ids._wms_lapse(picking)
            request.message_post(
                body=_(
                    "Delivery %s was cancelled: the request is back to draft, "
                    "it can be generated again or cancelled.",
                    picking.name,
                )
            )
            _logger.info(
                "outbound request %s back to draft: delivery %s cancelled",
                request.name,
                picking.name,
            )

    # ------------------------------------------------------------------
    # Modification urgente (décisions de l'exploitant du 9 octobre 2026)
    # ------------------------------------------------------------------
    def action_urgent_change(self):
        """Ouvrir une modification urgente, préremplie des valeurs actuelles."""
        self.ensure_one()
        changes = self.env["wms.outbound.change"]
        changes._wms_check_can_request()
        self._wms_check_urgent_change_allowed()
        changes._wms_check_no_pending(self)
        return {
            "type": "ir.actions.act_window",
            "name": _("Urgent Change"),
            "res_model": "wms.outbound.change",
            "view_mode": "form",
            "target": "current",
            "context": {"default_request_id": self.id},
        }

    def _wms_check_urgent_change_allowed(self):
        """Une demande dont le bon est ouvert et dont rien n'est encore pris."""
        self.ensure_one()
        picking = self.picking_id
        if self.state != "done" or not picking or picking.state in ("done", "cancel"):
            raise UserError(
                _(
                    "Request %s has no open delivery: only a request whose "
                    "delivery is neither done nor cancelled can receive an "
                    "urgent change.",
                    self.name,
                )
            )
        if picking._wms_preparation_started():
            raise UserError(
                _(
                    "Goods of delivery %s have already been scanned or loaded: "
                    "the request can no longer change. Handle the difference "
                    "at loading, through the loading control and its "
                    "discrepancies.",
                    picking.name,
                )
            )

    def _wms_change_lines(self):
        """Les lignes servies, celles qu'une modification urgente peut changer."""
        self.ensure_one()
        return self.line_ids.filtered(
            lambda line: line.state == "accepted" and line.quantity > 0
        )

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    def action_open_import_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Import Client Listing"),
            "res_model": "wms.outbound.request.import",
            "view_mode": "form",
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def action_download_import_sample(self):
        """Télécharger le classeur exemple de l'import, à côté du bouton d'import."""
        return {
            "type": "ir.actions.act_url",
            "url": "/wms_outbound_request/static/sample/exemple_demande_sortie.xlsx",
            "target": "self",
        }

    def action_open_import_report(self):
        """Ouvrir les lignes dans une liste de premier niveau (export natif)."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Import Report"),
            "res_model": "wms.outbound.request.line",
            "view_mode": "list,form",
            "domain": [("request_id", "=", self.id)],
            "context": {"default_request_id": self.id},
        }
