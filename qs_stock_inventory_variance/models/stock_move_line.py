# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, models

from .stock_move import check_done_reason


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        check_done_reason(lines)
        return lines

    def write(self, vals):
        res = super().write(vals)
        check_done_reason(self, vals)
        return res
