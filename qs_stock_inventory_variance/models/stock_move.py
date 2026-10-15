# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models


def check_done_reason(records, vals=None):
    """Moves and lines created or put done outside _action_done (a move created done,
    a line added to a done move) move stock too: their transfer needs its reason.
    Sudo is the native validation's own path, guarded in _action_done."""
    if records.env.su:
        return
    if vals is None or vals.keys() & {"state", "picking_id", "move_id"}:
        done = records.filtered(lambda record: record.state == "done")
        done.picking_id._qs_check_variance_reason()


class StockMove(models.Model):
    _inherit = "stock.move"

    # Set by stock.quant._get_inventory_move_values while a campaign line is applied,
    # so that its variance finds the move it created and the move's value.
    qs_inventory_variance_id = fields.Many2one(
        "qs.stock.inventory.variance",
        string="Inventory Variance",
        readonly=True,
        copy=False,
        index="btree_not_null",
    )

    @api.model_create_multi
    def create(self, vals_list):
        moves = super().create(vals_list)
        check_done_reason(moves)
        return moves

    def write(self, vals):
        res = super().write(vals)
        check_done_reason(self, vals)
        return res

    def _action_done(self, cancel_backorder=False):
        # Every validation path ends here: the Validate button, the backorder
        # wizard, batch transfers and direct calls.
        self.filtered(
            lambda move: move.state not in ("done", "cancel")
        ).picking_id._qs_check_variance_reason()
        return super()._action_done(cancel_backorder=cancel_backorder)
