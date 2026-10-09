# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class StockPackage(models.Model):
    """L'étiquette d'une palette annoncée, imprimée avant le camion.

    À la confirmation du listing, le colis de chaque palette naît vide : la
    marchandise n'entre en stock qu'à la validation de la réception. Le module
    de l'étiquette lit le stock du colis ; tant que la palette attend sa
    réception (brouillon) et que son colis ne porte rien, l'étiquette montre ce
    qu'elle annonce : son client, son article et, lot par lot, sa DLC et ses
    cartons. Son modèle se choisit de même sur la palette (son client, la
    catégorie de son article, le flux de réception), celui qu'elle aura une
    fois reçue. Sortie du brouillon, c'est le stock du colis qui fait foi,
    comme avant, même vide : une palette expédiée ou épuisée ne montre plus
    son annonce.
    """

    _inherit = "stock.package"

    def _wms_announced_pallet(self):
        """La palette que ce colis attend : en brouillon, le colis encore vide."""
        self.ensure_one()
        pallet = self.wms_pallet_id[:1]
        if pallet.state == "draft" and not self.contained_quant_ids:
            return pallet
        return pallet.browse()

    def _wms_label_owner(self):
        return super()._wms_label_owner() or self.wms_pallet_id[:1].owner_id

    def _wms_label_lines(self):
        pallet = self._wms_announced_pallet()
        if not pallet:
            return super()._wms_label_lines()
        product = pallet.product_id
        announced = [
            (allocation.lot_id.name or "", allocation.expiry_date, allocation.carton_qty)
            for allocation in pallet.lot_line_ids
        ] or [("", False, pallet.carton_qty)]
        return [
            {
                "product": product.display_name,
                "uom": product.uom_id.name,
                "quantity": cartons,
                "lot": lot,
                "expiry": expiry or False,
            }
            for lot, expiry, cartons in announced
        ]

    def _wms_label_template_criteria(self):
        criteria = super()._wms_label_template_criteria()
        pallet = self._wms_announced_pallet()
        if pallet:
            criteria.update(
                flow_type="incoming",
                partner=pallet.owner_id,
                category_code=self.env["wms.label.template"]._wms_onssa_category_code_of(
                    pallet.product_id.product_tmpl_id
                ),
            )
        return criteria
