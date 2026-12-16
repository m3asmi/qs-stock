# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Stock and reservation deltas share the alternative pallet's mutex."""

from odoo import api, models


_PACKAGE_STOCK_FIELDS = frozenset({
    "product_id", "location_id", "lot_id", "package_id", "owner_id",
    "company_id", "quantity", "reserved_quantity",
})


class StockQuant(models.Model):
    _inherit = "stock.quant"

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
        if _PACKAGE_STOCK_FIELDS.intersection(vals):
            packages = self.package_id | self.env["stock.package"].browse(
                vals.get("package_id") or []
            )
            packages._wms_lock_alternative_packages()
        return super().write(vals)

    def unlink(self):
        self.package_id._wms_lock_alternative_packages()
        return super().unlink()

    def _update_available_quantity(
        self, product_id, location_id, quantity=False, reserved_quantity=False,
        lot_id=None, package_id=None, owner_id=None, in_date=None,
    ):
        if package_id:
            package_id._wms_lock_alternative_packages(nowait=True)
        return super()._update_available_quantity(
            product_id, location_id, quantity=quantity,
            reserved_quantity=reserved_quantity, lot_id=lot_id,
            package_id=package_id, owner_id=owner_id, in_date=in_date,
        )
