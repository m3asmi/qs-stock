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
        moves = super()._action_done(cancel_backorder=cancel_backorder)
        moves.move_line_ids._wms_pallet_register_move()
        return moves
