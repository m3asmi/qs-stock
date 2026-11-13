# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models

PALLET_MOVE_ENTRY = "wms_scan_enforce.stock_barcodes_action_pallet_move"


class StockBarcodesAction(models.Model):
    _inherit = "stock.barcodes.action"

    def open_action(self):
        """L'entrée « Move a pallet » ouvre l'écran de scan du déplacement
        d'une palette (tâche 546) ; les autres entrées ouvrent leur action."""
        if len(self) == 1 and self == self.env.ref(
            PALLET_MOVE_ENTRY, raise_if_not_found=False
        ):
            return self.env["wiz.stock.barcodes.read.picking"]._wms_open_pallet_move()
        return super().open_action()
