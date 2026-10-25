# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, models
from odoo.exceptions import AccessError, UserError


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

        Il garde aussi son bon : déplacé vers un autre, il réécrirait
        l'historique du bon d'origine (décision du 18 octobre 2026). Le cœur ne
        change le bon que de mouvements pas encore faits (reliquat, rattachement
        à un bon).

        Le refus de rouvrir vaut pour toute société : aucun chemin d'Odoo ne
        rouvre un mouvement fait, et rouvert, il se supprimerait malgré
        ``_unlink_except_done_wms``. Le reste ne vaut que pour les mouvements
        d'une société logistique 3PL (``res.company.wms_3pl``) ; un tel
        mouvement fait garde aussi sa société, sans quoi il sortirait de la
        garde.
        """
        lines = self.env["stock.move.line"]
        if not lines._wms_may_correct_done():
            if (
                "state" in vals
                and vals["state"] != "done"
                and any(move.state == "done" for move in self)
            ):
                raise lines._wms_done_correction_error()
            done = self.filtered(
                lambda move: move.state == "done" and move.company_id.wms_3pl
            )
            # Ni hors d'une société 3PL, ni vers elle : entré, il y serait
            # corrigé sans responsable.
            target = self.env["res.company"].sudo().browse(vals.get("company_id"))
            if "company_id" in vals and any(
                move.state == "done"
                and move.company_id.id != vals["company_id"]
                and (move.company_id.wms_3pl or target.wms_3pl)
                for move in self
            ):
                raise lines._wms_done_correction_error()
            if "picking_id" in vals and any(
                move.picking_id.id != (vals["picking_id"] or False) for move in done
            ):
                raise AccessError(
                    self.env._(
                        "Only a stock manager can move a done stock move to "
                        "another transfer."
                    )
                )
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
