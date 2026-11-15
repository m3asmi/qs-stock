# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Protect outgoing pickings finalized directly through stock moves."""

from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def _action_done(self, cancel_backorder=False):
        completing = self.filtered(
            lambda move: move.picking_id
            and move.state not in ("done", "cancel")
            and not move.is_scrap
            and move.picked
        )
        completing.picking_id._wms_check_outgoing_transport()
        return super()._action_done(cancel_backorder=cancel_backorder)
