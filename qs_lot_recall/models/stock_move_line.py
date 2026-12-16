# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    # Restrict instead of Odoo's cascade: deleting a product would delete its done move
    # lines in the database, past their ondelete method (MA-2, CM-15).
    product_id = fields.Many2one(ondelete="restrict")
