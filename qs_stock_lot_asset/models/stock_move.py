# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def write(self, vals):
        done = any(move.state == "done" for move in self)
        res = super().write(vals)
        # The lines take the move's date and destination by recomputation, which their
        # write does not see.
        if done and {"date", "location_dest_id"} & set(vals):
            self.env["stock.move.line"]._qs_invalidate_lot_sold()
        return res

    def _action_done(self, cancel_backorder=False):
        # Here the moves and their lines are done (not yet in stock.move.line._action_done).
        moves = super()._action_done(cancel_backorder=cancel_backorder)
        if moves.move_line_ids.lot_id:
            self.env["stock.move.line"]._qs_invalidate_lot_sold()
        return moves
