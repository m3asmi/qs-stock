# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import models
from odoo.tools import SQL


class QsStockCommitmentAvailability(models.Model):
    _inherit = "qs.stock.commitment.availability"

    _depends = {"stock.lot": ["qs_hold_state"]}

    def _held_qty_sql(self):
        # A lot on hold (pending or blocked) is neither reserved nor moved:
        # what of it is on hand and not reserved is held. Its hold decision
        # already freed its reservations; one of another company may remain.
        return SQL(
            """
            CASE WHEN EXISTS (
                     SELECT 1
                       FROM stock_lot hold_lot
                      WHERE hold_lot.id = quant.lot_id
                        AND hold_lot.qs_hold_state != 'available'
                 )
                 THEN GREATEST(quant.physical_qty - quant.reserved_qty, 0)
                 ELSE 0
            END
            """
        )
