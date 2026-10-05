# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    wms_taux_assurance = fields.Float(
        string="Taux assurance (%)",
        default=0.0,
        help="Insurance rate applied to the declared value on incoming pickings.",
    )
