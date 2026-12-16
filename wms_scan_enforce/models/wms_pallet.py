# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Pallet eligibility changes share the approval's package mutex."""

from odoo import api, models


_ELIGIBILITY_FIELDS = frozenset({
    "company_id", "owner_id", "product_id", "package_id", "state",
    "wms_quarantined", "carton_qty", "residual_carton_qty", "lot_line_ids",
})


class WmsPallet(models.Model):
    _inherit = "wms.pallet"

    @api.model_create_multi
    def create(self, vals_list):
        default_package = self.default_get(["package_id"]).get("package_id")
        package_ids = {
            package_id for vals in vals_list
            if isinstance((package_id := vals.get("package_id", default_package)), int)
            and package_id > 0
        }
        self.env["stock.package"].browse(sorted(package_ids))._wms_lock_alternative_packages()
        return super().create(vals_list)

    def write(self, vals):
        if _ELIGIBILITY_FIELDS.intersection(vals):
            packages = self.package_id | self.env["stock.package"].browse(
                vals.get("package_id") or []
            )
            packages._wms_lock_alternative_packages()
        return super().write(vals)

    def unlink(self):
        self.package_id._wms_lock_alternative_packages()
        return super().unlink()
