# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from .reception_control_interface import has_server_guard


class ResCompany(models.Model):
    _inherit = "res.company"

    wms_oversize_last_digest_date = fields.Date(
        string="Oversized Pallet Last Digest Date",
        default=False,
        copy=False,
        readonly=True,
        help="Server-managed day of the last oversized pallet digest for this company.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("wms_oversize_last_digest_date"):
                raise AccessError(_("The oversized pallet digest state is server-managed."))
            vals["wms_oversize_last_digest_date"] = False
        return super().create(vals_list)

    def write(self, vals):
        if "wms_oversize_last_digest_date" in vals and not has_server_guard(self):
            raise AccessError(_("The oversized pallet digest state is server-managed."))
        return super().write(vals)
