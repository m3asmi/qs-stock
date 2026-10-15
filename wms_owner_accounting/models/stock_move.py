# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def _action_assign(self, force_qty=False):
        """Reserve one operation type at a time.

        stock_owner_restriction groups restricted moves by owner only, then
        reads the operation type's restriction on the whole group: one client's
        moves of two warehouses, reserved together (the scheduler, a multi-
        transfer reservation), would raise "Expected singleton". Each call
        below holds a single operation type.
        """
        types = self.picking_type_id
        if len(types) <= 1:
            return super()._action_assign(force_qty=force_qty)
        res = super(
            StockMove, self.filtered(lambda move: not move.picking_type_id)
        )._action_assign(force_qty=force_qty)
        for picking_type in types:
            super(
                StockMove,
                self.filtered(lambda move: move.picking_type_id == picking_type),
            )._action_assign(force_qty=force_qty)
        return res
