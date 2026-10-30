# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, fields, models


class StockMove(models.Model):
    _inherit = "stock.move"

    qs_secondary_quantity = fields.Float(
        string="Quantity in Second Unit",
        digits="Product Unit",
        compute="_compute_qs_secondary_quantity",
        help="Sum of the secondary quantities of the move's lines in the move's "
        "second unit, as Quantity sums their quantities. A line in another unit "
        "is left out.",
    )

    @api.depends(
        "secondary_uom_id",
        "move_line_ids.secondary_uom_id",
        "move_line_ids.secondary_uom_qty",
    )
    def _compute_qs_secondary_quantity(self):
        for move in self:
            unit = move.secondary_uom_id
            move.qs_secondary_quantity = (
                sum(
                    move.move_line_ids.filtered(
                        lambda line, unit=unit: line.secondary_uom_id == unit
                    ).mapped("secondary_uom_qty")
                )
                if unit
                else 0.0
            )
