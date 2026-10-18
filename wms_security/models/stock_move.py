# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, models
from odoo.exceptions import UserError


class StockMove(models.Model):
    _inherit = "stock.move"

    def write(self, vals):
        """Un mouvement fait ne quitte cet état que par un responsable du stock.

        Odoo donne l'écriture des mouvements à l'utilisateur du stock et ne
        garde pas leur état : remis en brouillon, un mouvement fait laisserait
        corriger ses lignes hors de la garde des lignes faites, puis repasserait
        à « fait » (décision du 18 octobre 2026). Ses chemins publics ne le
        rouvrent pas : l'annulation et la déréservation refusent un mouvement
        fait.
        """
        lines = self.env["stock.move.line"]
        if (
            "state" in vals
            and vals["state"] != "done"
            and not lines._wms_may_correct_done()
            and any(move.state == "done" for move in self)
        ):
            raise lines._wms_done_correction_error()
        return super().write(vals)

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
