# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models

from .stock_lot import RESERVING_KEY, cursor_marker


class StockMove(models.Model):
    _inherit = "stock.move"

    # A move's reservation (product_expiry narrows the same points with
    # with_expiration): a pending or blocked lot is left out. The _vals method
    # is also the one a chained move calls directly to take what its origin
    # moves brought (_action_assign), without _update_reserved_quantity.
    def _update_reserved_quantity_vals(
        self, need, location_id, lot_id=None, package_id=None, owner_id=None, strict=True
    ):
        with cursor_marker(self.env, RESERVING_KEY, True):
            return super()._update_reserved_quantity_vals(
                need, location_id, lot_id, package_id, owner_id, strict
            )

    def _get_available_quantity(
        self,
        location_id,
        lot_id=None,
        package_id=None,
        owner_id=None,
        strict=False,
        allow_negative=False,
    ):
        with cursor_marker(self.env, RESERVING_KEY, True):
            return super()._get_available_quantity(
                location_id, lot_id, package_id, owner_id, strict, allow_negative
            )

    # A quantity typed on a move without its lots (stock.move._set_quantity,
    # also the components of a manufacturing order): Odoo picks the quants
    # itself through _get_reserve_quantity. A held lot is left out there too,
    # a free lot is taken in its place; a held lot chosen by hand stays refused
    # by the guard on the lines.
    def _set_quantity_done_prepare_vals(self, qty):
        with cursor_marker(self.env, RESERVING_KEY, True):
            return super()._set_quantity_done_prepare_vals(qty)

    # An operation type that holds its lots: once the moves are done (their
    # lines are done before the moves, stock.move._action_done).
    def _action_done(self, cancel_backorder=False):
        moves = super()._action_done(cancel_backorder=cancel_backorder)
        moves.move_line_ids._qs_hold_done_lots()
        return moves
