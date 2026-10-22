# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    qs_commitment_alert_days = fields.Integer(
        related="company_id.qs_commitment_alert_days", readonly=False
    )
