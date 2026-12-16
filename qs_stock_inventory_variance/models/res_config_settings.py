# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    qs_inventory_recount_threshold = fields.Float(
        related="company_id.qs_inventory_recount_threshold", readonly=False
    )
