# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    qs_commitment_alert_days = fields.Integer(
        related="company_id.qs_commitment_alert_days", readonly=False
    )
