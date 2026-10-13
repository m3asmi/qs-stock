# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, models
from odoo.exceptions import UserError


class StockMove(models.Model):
    _inherit = "stock.move"

    @api.ondelete(at_uninstall=False)
    def _unlink_except_done_wms(self):
        """Un mouvement fait appartient à l'historique du stock, pour tous.

        Odoo ne refuse que le mouvement fait chaîné à un autre ; ses lignes
        faites sont protégées, pas le mouvement lui-même.
        """
        if any(move.state == "done" for move in self):
            raise UserError(
                self.env._(
                    "A done stock move cannot be deleted: it belongs to the "
                    "stock history."
                )
            )
