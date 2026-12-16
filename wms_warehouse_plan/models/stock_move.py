# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def _wms_destination_zones(self, dest_location):
        """Ajoute la chambre : sa catégorie fait la catégorie effective du
        moteur, même derrière une zone intermédiaire sans catégorie."""
        zones = super()._wms_destination_zones(dest_location)
        chamber = dest_location.wms_chamber_id
        if chamber.wms_zone_category_id.active:
            zones |= chamber
        return zones
