# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .stock_lot import DECISION_TYPES, HOLD_STATES


class QsStockLotHoldDecision(models.Model):
    _name = "qs.stock.lot.hold.decision"
    _description = "Lot Hold Decision"
    _order = "date desc, id desc"
    _rec_name = "lot_id"

    lot_id = fields.Many2one(
        "stock.lot", string="Lot", required=True, index=True, ondelete="restrict"
    )
    product_id = fields.Many2one(related="lot_id.product_id")
    # Set once, from the lot (or the deciding company, for a lot shared by all
    # companies): a decision does not follow a later change of its lot.
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, readonly=True, index=True
    )
    state_from = fields.Selection(HOLD_STATES, string="From", required=True)
    state_to = fields.Selection(HOLD_STATES, string="To", required=True)
    decision_type = fields.Selection(DECISION_TYPES, string="Decision", required=True)
    reason = fields.Text(required=True)
    user_id = fields.Many2one("res.users", string="Author", required=True)
    date = fields.Datetime(required=True, default=fields.Datetime.now)

    # A decision is a record of what happened (CM-10): only the module's own
    # methods create it, in sudo, and nobody but the superuser changes it.
    @api.model_create_multi
    def create(self, vals_list):
        self._check_superuser()
        return super().create(vals_list)

    def write(self, vals):
        self._check_superuser()
        return super().write(vals)

    def unlink(self):
        self._check_superuser()
        return super().unlink()

    @api.model
    def _check_superuser(self):
        if not self.env.su:
            raise AccessError(
                _("A lot hold decision is neither created, modified nor deleted by hand.")
            )
