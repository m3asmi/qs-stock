# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class ProductProduct(models.Model):
    _inherit = "product.product"

    def write(self, vals):
        """Rendre une variante stockable avec sa catégorie ONSSA, en une écriture.

        L'ORM écrit les champs hérités du modèle un par un sur le modèle
        d'article, dans son ordre à lui : ``is_storable`` peut y arriver avant
        la catégorie, et le contrôle de ``product.template.write`` refuserait
        une écriture pourtant complète. La catégorie est donc écrite d'abord.
        """
        if vals.get("is_storable") and vals.get("wms_zone_category_id"):
            super().write({"wms_zone_category_id": vals["wms_zone_category_id"]})
        return super().write(vals)
