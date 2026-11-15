# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    wms_require_outgoing_transport = fields.Boolean(
        string="Require Transport Details on Outgoing Transfers",
        default=False,
        help="Require a carrier name and vehicle plate before an outgoing "
        "transfer is validated. The driver's name remains optional.",
    )
