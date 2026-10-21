# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def _action_done(self, cancel_backorder=False):
        """Enregistrer l'entame des palettes au moment où la sortie devient réelle.

        Le hook est posé sur `_action_done` et non sur `button_validate` : les
        sorties ne passent pas toutes par un bouton — un cron, un import ou un
        picking rattaché à une vague valident par le même chemin bas niveau, et
        une palette entamée par l'un d'eux resterait sinon annoncée pleine.
        """
        # Dernier rempart de la quarantaine : quel que soit le chemin de la
        # réservation, une palette en quarantaine ne sort que depuis sa zone.
        self.move_line_ids._wms_check_quarantine_pick()
        # Vider le colis d'une palette reçue hors d'un transfert la ferait lire
        # épuisée, sa marchandise toujours en stock : un responsable seul.
        self.move_line_ids._wms_check_pallet_unpack()
        # Une palette ne reçoit que son article, à son client.
        self.move_line_ids._wms_check_pallet_content()
        moves = super()._action_done(cancel_backorder=cancel_backorder)
        moves.move_line_ids._wms_pallet_register_move()
        return moves

    def _get_available_move_lines(self, assigned_moves_ids, partially_available_moves_ids):
        """Un mouvement chaîné ne prend pas une palette en quarantaine.

        Odoo réserve ce que les mouvements d'origine ont apporté par une
        recherche stricte, sur leur emplacement et leur colis exacts, que
        ``stock.quant._get_gather_domain`` laisse entière : le filtre se pose
        ici, avec la même exception (source dans la zone de quarantaine).
        """
        available = super()._get_available_move_lines(
            assigned_moves_ids, partially_available_moves_ids
        )
        if not available or self.location_id._wms_is_quarantine_area():
            return available
        package_ids = self.env["stock.quant"]._wms_quarantined_package_ids()
        return {
            key: quantity
            for key, quantity in available.items()
            if key[2].id not in package_ids
        }
