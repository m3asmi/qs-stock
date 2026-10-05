# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import fields, models


class ResCompany(models.Model):
    """Add company-level default insurance rate for 3PL billing."""

    _inherit = "res.company"

    wms_insurance_rate = fields.Float(
        string="Default Insurance Rate (%)",
        default=0.0,
        digits=(10, 4),
        help=(
            "Default 3PL insurance rate (% of declared value). "
            "Can be overridden per contract via wms.tariff.config."
        ),
    )
