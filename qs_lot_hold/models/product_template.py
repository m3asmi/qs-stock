# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    qs_lot_release_required = fields.Boolean(
        string="Lot Release Required",
        help="Each new lot of this product is created pending, by any route "
        "(receipt, production, import, manual entry), until a release decision.",
    )
