# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    wms_zone_category_id = fields.Many2one(
        comodel_name="wms.zone.category",
        string="Product Storage Category",
        help="Storage category for this product. "
        "Stock moves will be blocked when the destination zone's storage "
        "category is declared incompatible with this category.",
    )
