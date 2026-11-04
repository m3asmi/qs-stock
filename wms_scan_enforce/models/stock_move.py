# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models
from odoo.exceptions import AccessError

from .stock_move_line import check_forced, post_forced_notes, wms_scan_armed

# Le choix de reliquat d'``stock_barcodes`` qui clôt la demande du mouvement à
# la validation ; « en attente » la laisse ouverte.
_CLOSING_ACTIONS = ("create_backorder", "skip_backorder")


class StockMove(models.Model):
    _inherit = "stock.move"

    # Sur une sortie armée, finir sans scan revient au responsable du stock,
    # noté au bon (décision du lead du 04/11/2026). Deux puits, deux rôles :
    # l'écriture du choix de reliquat tient la carte vide (rien de scanné) ;
    # la validation tient l'abandon de la demande non couverte, quelle que
    # soit l'écriture qui l'a laissée sans couverture.

    def write(self, vals):
        homes = self._wms_marked_homes(vals)
        if not homes:
            return self._wms_write(vals)
        # Refusée, le mouvement reste sur son bon, même pour un appelant qui
        # intercepterait l'erreur.
        with self.env.cr.savepoint():
            result = self._wms_write(vals)
            for move, home in homes.items():
                picking = move.picking_id
                if (
                    wms_scan_armed(picking)
                    and picking != home
                    and picking.backorder_id != home
                ):
                    raise AccessError(
                        self.env._(
                            "A scanned move line stays on the transfer it was "
                            "scanned on."
                        )
                    )
        return result

    def _wms_marked_homes(self, vals):
        """{mouvement aux lignes marquées : son bon} avant une écriture qui
        le change de bon, hors sudo. Une marque ne vaut que sur le bon où elle
        a été posée (relecture 12) : le reliquat d'Odoo, qui passe le
        mouvement sur un bon dont il est le reliquat, la garde."""
        if self.env.su or "picking_id" not in vals:
            return {}
        return {
            move: move.picking_id
            for move in self
            if any(
                line.barcode_scanned or line.barcode_scan_state == "done_forced"
                for line in move.move_line_ids
            )
        }

    def _wms_write(self, vals):
        """Clore un mouvement d'une sortie armée dont rien n'est scanné ni
        « terminé » (carte « terminée » sans ligne, écriture directe) revient
        au responsable. Seuls les mouvements dont la décision change sont
        jugés : la réécrire ne clôt rien de plus."""
        action = vals.get("barcode_backorder_action")
        if action not in _CLOSING_ACTIONS or self.env.su:
            return super().write(vals)
        empty = self.filtered(
            lambda move: move.barcode_backorder_action != action
            and wms_scan_armed(move.picking_id)
            and not move._wms_covered_qty()
        )
        trace = empty._wms_gap_trace()
        check_forced(self.env, trace)
        result = super().write(vals)
        post_forced_notes(self.env, trace)
        return result

    def _action_done(self, cancel_backorder=False):
        """Valider sans reliquat (« Pas de reliquat » d'Odoo, ou le choix
        ``skip_backorder`` d'``stock_barcodes``) abandonne la demande que les
        lignes scannées ou « terminées » ne couvrent pas : sur une sortie armée,
        le responsable seul, noté au bon avec l'écart. Avec un reliquat, rien
        n'est abandonné."""
        if not self.env.su:
            abandoned = (
                self
                if cancel_backorder
                else self.filtered(
                    lambda move: move.barcode_backorder_action == "skip_backorder"
                )
            )
            trace = abandoned.filtered(
                lambda move: wms_scan_armed(move.picking_id)
                and move.product_id.uom_id.compare(
                    move._wms_covered_qty(), move.product_qty
                )
                < 0
            )._wms_gap_trace()
            check_forced(self.env, trace)
            post_forced_notes(self.env, trace)
        return super()._action_done(cancel_backorder=cancel_backorder)

    def _wms_covered_qty(self):
        """Ce que les lignes scannées ou « terminées » ont prélevé, dans
        l'unité du produit. Une ligne couvre son prélevé, jamais sa
        réservation : un scan partiel laisse ``barcode_scanned`` posé
        (``stock_barcodes`` ``_process_stock_move_line``), et « terminée » finit
        la ligne avec son prélevé (``action_todo_next``)."""
        self.ensure_one()
        return sum(
            line.uom_id._compute_quantity(
                line.qty_picked, self.product_id.uom_id, round=False
            )
            for line in self.move_line_ids
            if line.barcode_scanned or line.barcode_scan_state == "done_forced"
        )

    def _wms_gap_trace(self):
        """(bon, valeurs de la note) de chaque mouvement : l'écart non
        couvert ; un mouvement n'a ni lot ni palette."""
        trace = []
        for move in self:
            uom = move.product_id.uom_id
            trace.append(
                (
                    move.picking_id,
                    {
                        "product": move.product_id.display_name,
                        "lot": "-",
                        "package": "-",
                        "qty": uom.round(move.product_qty - move._wms_covered_qty()),
                        "uom": uom.name,
                    },
                )
            )
        return trace
