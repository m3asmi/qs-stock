# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Pallet lot and expiry edits share the approval's package mutex."""

from odoo import api, models


_ELIGIBILITY_FIELDS = frozenset({
    "pallet_id", "lot_id", "expiry_date", "carton_qty", "residual_carton_qty",
})


class WmsPalletLot(models.Model):
    _inherit = "wms.pallet.lot"

    @api.model_create_multi
    def create(self, vals_list):
        default_pallet = self.default_get(["pallet_id"]).get("pallet_id")
        pallet_ids = {
            pallet_id for vals in vals_list
            if isinstance((pallet_id := vals.get("pallet_id", default_pallet)), int)
            and pallet_id > 0
        }
        packages = self.env["wms.pallet"].browse(sorted(pallet_ids)).package_id
        packages._wms_lock_alternative_packages()
        return super().create(vals_list)

    def write(self, vals):
        if _ELIGIBILITY_FIELDS.intersection(vals):
            packages = self.pallet_id.package_id | self.env["wms.pallet"].browse(
                vals.get("pallet_id") or []
            ).package_id
            packages._wms_lock_alternative_packages()
        return super().write(vals)

    def unlink(self):
        self.pallet_id.package_id._wms_lock_alternative_packages()
        return super().unlink()
