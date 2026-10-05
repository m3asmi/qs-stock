# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_taux_assurance = fields.Float(
        related="company_id.wms_taux_assurance",
        readonly=False,
        string="Taux assurance (%)",
    )
