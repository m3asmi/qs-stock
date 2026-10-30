# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    # Odoo Community shows the company's nomenclature nowhere (the setting is Enterprise's
    # stock_barcode): without it, a company could not choose the GS1 one.
    qs_barcode_nomenclature_id = fields.Many2one(
        related="company_id.nomenclature_id",
        readonly=False,
        string="Barcode Nomenclature",
    )
