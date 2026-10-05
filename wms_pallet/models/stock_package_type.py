# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, models
from odoo.exceptions import ValidationError

from .wms_pallet import _wms_reusable_package_message


class StockPackageType(models.Model):
    """Troisième et dernière garde du type de colis (cf. `wms.pallet`).

    Sans elle, basculer un type existant en « réutilisable » viderait d'un coup
    toutes les palettes qui l'utilisent, au premier rangement de chacune.
    """

    _inherit = "stock.package.type"

    @api.constrains("package_use")
    def _check_wms_pallet_package_use(self):
        reusable = self.filtered(lambda kind: kind.package_use == "reusable")
        if not reusable:
            return
        packages = self.env["stock.package"].search(
            [("package_type_id", "in", reusable.ids)]
        )
        if not packages:
            return
        pallet = self.env["wms.pallet"].search(
            [("package_id", "in", packages.ids)], limit=1
        )
        if pallet:
            raise ValidationError(_wms_reusable_package_message(self.env, pallet))
