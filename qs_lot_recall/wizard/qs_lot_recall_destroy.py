# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from ..models.qs_lot_recall import MANAGER_GROUP, RECALL_WRITE, RECALL_WRITE_KEY


class QsLotRecallDestroy(models.TransientModel):
    """Record a destruction at a customer: a native scrap move of the lot from the
    customer's location, then the destruction with its attestation. The hold operation
    of qs_lot_hold destroys from the warehouses only (internal locations)."""

    _name = "qs.lot.recall.destroy"
    _description = "Record a Destruction at a Customer"

    recall_id = fields.Many2one("qs.lot.recall", string="Recall", required=True, readonly=True)
    # The wizard holds an attestation: read in the company of its recall only.
    company_id = fields.Many2one(related="recall_id.company_id", store=True)
    line_id = fields.Many2one(
        "qs.lot.recall.line",
        string="Lot",
        required=True,
        domain="[('recall_id', '=', recall_id)]",
    )
    allowed_partner_ids = fields.Many2many("res.partner", compute="_compute_allowed_partner_ids")
    partner_id = fields.Many2one(
        "res.partner",
        string="Customer",
        required=True,
        domain="[('commercial_partner_id', 'in', allowed_partner_ids)]",
        help="A customer the lot was delivered to, as its dossier at the opening shows.",
    )
    quantity = fields.Float(digits="Product Unit", required=True)
    uom_id = fields.Many2one(related="line_id.uom_id")
    attestation = fields.Binary(string="Destruction Attestation", required=True)
    attestation_name = fields.Char(string="Attestation File Name")

    @api.depends("line_id")
    def _compute_allowed_partner_ids(self):
        for wizard in self:
            wizard.allowed_partner_ids = wizard.line_id._qs_customers()

    def action_confirm(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group(MANAGER_GROUP):
            raise AccessError(self.env._("Only Recalls: Manager records a destruction."))
        # The recall checked open in the database and locked before anything is read or
        # written: a refusal leaves no stock move behind, and a closing running at the same
        # time is serialized with this destruction (`_qs_touch_open`). The right first.
        self.recall_id.check_access("read")
        self.recall_id._qs_touch_open()
        self._qs_check()
        self._qs_destroy()
        return {"type": "ir.actions.act_window_close"}

    def _qs_check(self):
        line = self.line_id
        if self.recall_id.state != "open" or line.recall_id != self.recall_id:
            raise UserError(
                self.env._("A destruction is recorded on an open recall, for its lots.")
            )
        if self.partner_id.commercial_partner_id not in line._qs_customers():
            raise UserError(
                self.env._(
                    "%(customer)s did not receive lot %(lot)s, as the dossier of the opening "
                    "shows.",
                    customer=self.partner_id.display_name,
                    lot=line.lot_id.display_name,
                )
            )
        if line.uom_id.compare(self.quantity, 0.0) <= 0:
            raise UserError(self.env._("A destroyed quantity is above zero."))
        returned, destroyed, unrecovered = line._qs_live_figures()[line]
        gap = line.qty_distributed - returned - destroyed - unrecovered
        if line.uom_id.compare(self.quantity, gap) > 0:
            raise UserError(
                self.env._(
                    "Only %(gap)s of lot %(lot)s are left to account for.",
                    gap=self.recall_id._qs_format(gap),
                    lot=line.lot_id.display_name,
                )
            )
        if not (self.attestation and self.attestation.size):
            raise UserError(self.env._("A destruction at a customer needs its attestation."))

    def _qs_destroy(self):
        recall = self.recall_id
        company = recall.company_id
        lot = self.line_id.lot_id
        product = lot.product_id
        source = self.partner_id.with_company(company).property_stock_customer
        destination = company.scrap_location_id
        if source.usage != "customer" or not destination:
            raise UserError(
                self.env._(
                    "The customer location of %(customer)s or the scrap location of "
                    "%(company)s is missing.",
                    customer=self.partner_id.display_name,
                    company=company.name,
                )
            )
        move = (
            self.env["stock.move"]
            .with_company(company)
            .create(
                {
                    "product_id": product.id,
                    "uom_id": product.uom_id.id,
                    "product_uom_qty": self.quantity,
                    "location_id": source.id,
                    "location_dest_id": destination.id,
                    "partner_id": self.partner_id.id,
                    "company_id": company.id,
                    "origin": recall.name,
                }
            )
        )
        move._action_confirm(merge=False)
        move.move_line_ids.unlink()
        self.env["stock.move.line"].with_company(company).create(
            {
                "move_id": move.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "lot_id": lot.id,
                "quantity": self.quantity,
                "location_id": source.id,
                "location_dest_id": destination.id,
            }
        )
        move._action_scrap()
        # sudo and marker: a destruction is recorded by this wizard only; no group has the
        # right to create, change or delete one.
        self.env["qs.lot.recall.destruction"].sudo().with_context(
            **{RECALL_WRITE_KEY: RECALL_WRITE}
        ).create(
            {
                "recall_id": recall.id,
                "lot_id": lot.id,
                "partner_id": self.partner_id.id,
                "move_id": move.id,
                "date": fields.Datetime.now(),
                "user_id": self.env.uid,
                "attestation": self.attestation,
                "attestation_name": self.attestation_name,
            }
        )
        recall._message_log(
            body=Markup("<p>%s</p>")
            % self.env._(
                "%(quantity)s of lot %(lot)s destroyed at %(customer)s, with attestation "
                "(%(move)s).",
                quantity=recall._qs_format(self.quantity),
                lot=lot.display_name,
                customer=self.partner_id.display_name,
                move=move.reference or move.display_name,
            )
        )
