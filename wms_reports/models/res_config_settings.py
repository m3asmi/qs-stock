# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_require_outgoing_transport = fields.Boolean(
        related="company_id.wms_require_outgoing_transport",
        readonly=False,
    )
