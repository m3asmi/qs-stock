# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_last_lot_threshold = fields.Integer(
        related="company_id.wms_last_lot_threshold",
        readonly=False,
    )
