# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    qs_recall_notification_partner_ids = fields.Many2many(
        related="company_id.qs_recall_notification_partner_ids", readonly=False
    )
    qs_recall_deputy_delay = fields.Integer(
        related="company_id.qs_recall_deputy_delay", readonly=False
    )
    qs_recall_deputy_ids = fields.Many2many(
        related="company_id.qs_recall_deputy_ids", readonly=False
    )
