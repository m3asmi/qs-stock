# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .wms_pallet import _wms_reusable_package_message


class StockPackage(models.Model):
    """Reverse link to the pallet.

    ``ondelete="restrict"`` on the pallet side already blocks deleting a package
    that still carries one; this field exists so the link is navigable from the
    package, which is where warehouse staff start from when scanning.
    """

    _inherit = "stock.package"

    wms_pallet_id = fields.One2many(
        comodel_name="wms.pallet",
        inverse_name="package_id",
        string="Pallet",
    )

    @api.constrains("package_type_id")
    def _check_wms_pallet_package_use(self):
        """Deuxième garde du type de colis (cf. `wms.pallet`).

        La contrainte portée par la palette ne voit que la pose du
        `package_id` ; retyper le colis après coup passerait à côté d'elle.
        """
        for package in self:
            if package.package_type_id.package_use != "reusable":
                continue
            pallet = package.wms_pallet_id[:1]
            if pallet:
                raise ValidationError(_wms_reusable_package_message(self.env, pallet))
