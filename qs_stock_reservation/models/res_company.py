# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    qs_commitment_alert_days = fields.Integer(
        string="Commitment Alert Delay",
        default=90,
        help="Days after which a committed stock commitment is flagged for review, "
        "by default. A commitment is never released automatically.",
    )
