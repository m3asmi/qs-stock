# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class StockLocation(models.Model):
    _inherit = "stock.location"

    wms_zone_category_id = fields.Many2one(
        comodel_name="wms.zone.category",
        string="Zone Storage Category",
        help="Storage category for this zone. "
        "Stock moves into this zone will be blocked if the product's "
        "storage category is declared incompatible.",
    )
