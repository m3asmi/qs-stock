# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une ligne de la demande de sortie client — le fichier, qualifié.

Le couple ``state`` + ``rejection_reason`` porte le rapport d'import, sur la
même grille que TASK-061 : deux formats de rapport pour le même besoin
dérouteraient les équipes. Les préfixes de motif sont stables — ce sont eux
que les compteurs de la demande ventilent.

Une ligne n'est jamais saisie à la main : elle est la transcription d'une
ligne du fichier client. Toute création, modification ou suppression passe
donc par le flux serveur (assistant d'import, proposition, génération du
picking) — sans quoi la comparaison « chargé / demandé » au chargement porterait sur
une demande retouchée après coup.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .security import has_server_guard

# Préfixes des motifs de rejet — lus par les compteurs du rapport.
REASON_MISSING = "missing:"
REASON_DUPLICATE = "duplicate:"
REASON_UNKNOWN_PRODUCT = "unknown_product:"
REASON_UNAVAILABLE = "unavailable:"
REASON_OWNER_MISMATCH = "owner_mismatch:"
REASON_UNIT = "unit:"


class WmsOutboundRequestLine(models.Model):
    _name = "wms.outbound.request.line"
    _description = "Outbound Request Line"
    _order = "request_id, sequence, id"
    _check_company_auto = True

    request_id = fields.Many2one(
        comodel_name="wms.outbound.request",
        required=True,
        ondelete="cascade",
        index=True,
        check_company=True,
    )
    company_id = fields.Many2one(
        related="request_id.company_id", store=True, readonly=True, index=True
    )
    owner_id = fields.Many2one(
        related="request_id.owner_id",
        store=True,
        readonly=True,
        index=True,
        string="Owner (Client)",
    )
    sequence = fields.Integer(string="#", default=10)

    # ── Champs du fichier ────────────────────────────────────────────────
    client_ref = fields.Char(string="Client Reference")
    product_ref = fields.Char(string="Product Reference")
    product_id = fields.Many2one(
        comodel_name="product.product", string="Article", index=True
    )
    product_name = fields.Char(string="Designation")
    unit_label = fields.Char(
        string="Unit (file)",
        help="Unité telle qu'écrite dans le fichier client. Une unité non "
        "résolue est un rejet, jamais une conversion implicite.",
    )
    quantity_requested = fields.Integer(string="Requested (cartons)")
    quantity_available = fields.Integer(
        string="Available (cartons)",
        help="Disponible chez ce client au moment de l'import, déduction "
        "faite de ce que les lignes précédentes du même fichier engagent.",
    )
    quantity = fields.Integer(
        string="Retained (cartons)",
        help="Quantité retenue pour la préparation : la quantité demandée, "
        "ou le disponible lorsque la demande le dépasse (ligne partielle).",
    )
    is_partial = fields.Boolean(
        string="Partial",
        help="La quantité demandée dépasse le stock disponible du client : la "
        "ligne est servie au disponible et signalée au rapport.",
    )
    pallet_ref = fields.Char(string="Pallet Reference")
    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Imposed Pallet",
        readonly=True,
        index="btree_not_null",
        check_company=True,
        help="Palette nommée par la colonne « Palette » du fichier client, "
        "résolue à l'import : la seule que la proposition et la réservation "
        "du bon de sortie prennent pour cette ligne, jamais remplacée.",
    )
    lot_name = fields.Char(string="Lot")
    lot_id = fields.Many2one(
        comodel_name="stock.lot", string="Stock Lot", check_company=True
    )
    expiry_date = fields.Date(string="DLC")

    # ── Qualification ────────────────────────────────────────────────────
    state = fields.Selection(
        selection=[("accepted", "Accepted"), ("rejected", "Rejected")],
        required=True,
        default="accepted",
        index=True,
    )
    rejection_reason = fields.Text(string="Rejection Reason")

    # ── Préparation proposée ─────────────────────────────────────────────
    proposed_pallet_ids = fields.Many2many(
        comodel_name="wms.pallet",
        relation="wms_outbound_line_pallet_rel",
        column1="line_id",
        column2="pallet_id",
        string="Proposed Pallets",
        readonly=True,
    )
    proposed_location_ids = fields.Many2many(
        comodel_name="stock.location",
        string="Proposed Locations",
        compute="_compute_proposed_location_ids",
        help="Emplacements des palettes proposées — la liste transmise au "
        "coordinateur logistique.",
    )
    move_id = fields.Many2one(
        comodel_name="stock.move",
        string="Generated Move",
        readonly=True,
        copy=False,
        index=True,
    )

    _quantity_non_negative = models.Constraint(
        "CHECK(quantity >= 0)",
        "A request line cannot retain a negative quantity.",
    )
    _quantity_requested_non_negative = models.Constraint(
        "CHECK(quantity_requested >= 0)",
        "A request line cannot request a negative quantity.",
    )

    # ------------------------------------------------------------------
    # Frontière d'écriture — la ligne est serveur-managée
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if not has_server_guard(self):
            raise AccessError(
                _("Outbound request lines are created by the import wizard only.")
            )
        return super().create(vals_list)

    def write(self, vals):
        if not has_server_guard(self):
            raise AccessError(
                _("Outbound request lines transcribe the client file and are "
                  "server-managed.")
            )
        return super().write(vals)

    def unlink(self):
        if not has_server_guard(self):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise AccessError(
                _("Outbound request lines cannot be deleted outside the "
                  "import workflow.")
            )
        return super().unlink()

    # ------------------------------------------------------------------
    # Calculs
    # ------------------------------------------------------------------
    @api.depends("proposed_pallet_ids.location_id")
    def _compute_proposed_location_ids(self):
        for line in self:
            line.proposed_location_ids = line.proposed_pallet_ids.mapped(
                "location_id"
            )

    @api.depends("sequence", "product_ref", "client_ref")
    def _compute_display_name(self):
        for line in self:
            line.display_name = "#%d — %s / %s" % (
                line.sequence or 0,
                line.product_ref or "?",
                line.client_ref or "?",
            )

    def _report_entry(self):
        """Une ligne du rapport d'import, motif compris (INV-128)."""
        self.ensure_one()
        if self.state == "rejected":
            return "#%d %s — %s" % (
                self.sequence or 0,
                self.product_ref or _("(no reference)"),
                self.rejection_reason or _("rejected"),
            )
        if self.is_partial:
            return "#%d %s — %s" % (
                self.sequence or 0,
                self.product_ref or "",
                _(
                    "partial: %(kept)s carton(s) retained out of %(asked)s requested.",
                    kept=self.quantity,
                    asked=self.quantity_requested,
                ),
            )
        return "#%d %s — %s" % (
            self.sequence or 0,
            self.product_ref or "",
            _("accepted: %s carton(s).", self.quantity),
        )
