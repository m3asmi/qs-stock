# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class StockPackageType(models.Model):
    _inherit = "stock.package.type"

    qs_is_pallet = fields.Boolean(
        string="Pallet",
        help="Packages of this type are pallets: named by an SSCC when the company has a GS1 "
        "company prefix, filled by the palletisation of a transfer.",
    )
    qs_packages_per_pallet = fields.Integer(
        string="Packages per Pallet",
        help="Number of packages the palletisation puts on one pallet of this type.",
    )

    @api.constrains("qs_packages_per_pallet")
    def _check_qs_packages_per_pallet(self):
        if any(package_type.qs_packages_per_pallet < 0 for package_type in self):
            raise ValidationError(
                self.env._("The number of packages per pallet must be positive.")
            )

    def _qs_pallet_capacity(self, product, uom):
        """Quantity of `product`, in `uom`, one pallet of this type holds, or 0.

        The native capacity of a package type is a unit of measure (packaging) linked to it
        (`uom.uom.package_type_id`), as the native put-in-pack wizard reads it. The product's
        own packagings come first; otherwise the first unit linked to the type, as the native
        wizard does.
        """
        self.ensure_one()
        pallet_uom = product.uom_ids.filtered(lambda u: u.package_type_id == self)[:1]
        if not pallet_uom:
            pallet_uom = self.env["uom.uom"].search([("package_type_id", "=", self.id)], limit=1)
        if not pallet_uom:
            return 0.0
        return pallet_uom._compute_quantity(1, uom, round=False, raise_if_failure=False)
