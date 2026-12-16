# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models


class StockPicking(models.Model):
    """La réception réimprime les étiquettes de ses palettes (décision du
    8 octobre 2026), comme sa fiche de contrôle et son listing."""

    _inherit = "stock.picking"

    def action_wms_print_pallet_labels(self):
        """Imprimer les étiquettes des palettes de la réception, la plus
        profonde d'abord. Bouton public : il ne demande que de lire la
        réception."""
        self.check_access("read")
        return self._wms_label_pallets()._wms_action_print_labels()

    def _wms_label_pallets(self):
        """Les palettes que la réception reçoit.

        Celles que sa fiche de contrôle compte, et celles qui lui sont
        annoncées par le listing confirmé dans cette réception. Quand la
        palette connaît sa réception (``picking_id``, posé par
        ``wms_reception_valuation``, module optionnel), elle suit celle-ci :
        une palette partie dans un reliquat reste au reliquat, une palette qui
        n'en connaît aucune (listing confirmé avant l'installation du module)
        reste à son listing.
        """
        pallets = self.wms_reception_control_ids.line_ids.pallet_id
        listed = self.env["wms.reception.listing"].search(
            [("picking_id", "in", self.ids)]
        ).line_ids.pallet_id
        pallet_model = self.env["wms.pallet"]
        if "picking_id" not in pallet_model._fields:
            return pallets | listed
        return (
            pallets
            | pallet_model.search([("picking_id", "in", self.ids)])
            | listed.filtered(lambda pallet: not pallet.picking_id)
        )
