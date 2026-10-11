# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_accept_multi_lot_pallet = fields.Boolean(
        related="company_id.wms_accept_multi_lot_pallet",
        readonly=False,
    )
