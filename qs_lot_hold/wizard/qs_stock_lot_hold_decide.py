# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models
from odoo.tools.misc import clean_context

from ..models.stock_lot import DECISION_TYPES


class QsStockLotHoldDecide(models.TransientModel):
    _name = "qs.stock.lot.hold.decide"
    _description = "Lot Hold Decision Wizard"

    lot_id = fields.Many2one("stock.lot", string="Lot", required=True)
    decision_type = fields.Selection(DECISION_TYPES, string="Decision", required=True)
    reason = fields.Text(required=True)

    def action_confirm(self):
        self.ensure_one()
        # The wizard's default_* keys must not reach the records it writes.
        # A dict replaces the context: `**` would keep the keys clean_context removes.
        # pylint: disable-next=context-overridden
        lot = self.lot_id.with_context(clean_context(self.env.context))
        lot._qs_decide(self.decision_type, self.reason)
        return {"type": "ir.actions.act_window_close"}
