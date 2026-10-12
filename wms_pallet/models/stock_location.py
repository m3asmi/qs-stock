# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class StockLocation(models.Model):
    _inherit = "stock.location"

    def _wms_is_quarantine_area(self):
        """Emplacement situé dans une zone de quarantaine.

        La zone de quarantaine est une zone relais (``wms_relay_zone``, qui
        redéfinit cette méthode) : sans elle, aucun emplacement ne l'est.
        """
        return False
