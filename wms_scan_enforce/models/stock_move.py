# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models

from .stock_move_line import check_forced, post_forced_notes, wms_scan_armed

# Le choix de reliquat d'``stock_barcodes`` qui clôt la demande du mouvement à
# la validation ; « en attente » la laisse ouverte.
_CLOSING_ACTIONS = ("create_backorder", "skip_backorder")


class StockMove(models.Model):
    _inherit = "stock.move"

    def write(self, vals):
        """Clore la demande d'un mouvement d'une sortie armée sans que des
        lignes scannées la couvrent (carte « terminée » sans ligne, écriture
        directe) revient au responsable du stock, noté au bon (décision du lead
        du 04/11/2026).

        Jugée après l'écriture, sur la demande écrite, dans un point de
        sauvegarde : refusée, rien ne reste. Seuls les mouvements dont la
        décision change sont jugés : la réécrire ne clôt rien de plus."""
        action = vals.get("barcode_backorder_action")
        if action not in _CLOSING_ACTIONS or self.env.su:
            return super().write(vals)
        changed = self.filtered(lambda move: move.barcode_backorder_action != action)
        with self.env.cr.savepoint():
            result = super().write(vals)
            trace = changed._wms_uncovered_trace()
            check_forced(self.env, trace)
        post_forced_notes(self.env, trace)
        return result

    def _wms_uncovered_trace(self):
        """(bon, valeurs de la note) des mouvements d'une sortie armée dont la
        demande dépasse ce que les lignes scannées ou « terminées » ont
        prélevé ; rien en sudo. Une ligne couvre son prélevé, jamais sa
        réservation : un scan partiel laisse ``barcode_scanned`` posé
        (``stock_barcodes`` ``_process_stock_move_line``), et « terminée » finit
        la ligne avec son prélevé (``action_todo_next``)."""
        if self.env.su:
            return []
        trace = []
        for move in self:
            if not wms_scan_armed(move.picking_id):
                continue
            covered = sum(
                line.uom_id._compute_quantity(
                    line.qty_picked, move.product_id.uom_id, round=False
                )
                for line in move.move_line_ids
                if line.barcode_scanned or line.barcode_scan_state == "done_forced"
            )
            uom = move.product_id.uom_id
            if uom.compare(covered, move.product_qty) >= 0:
                continue
            # La note dit l'écart non couvert ; un mouvement n'a ni lot ni
            # palette.
            trace.append(
                (
                    move.picking_id,
                    {
                        "product": move.product_id.display_name,
                        "lot": "-",
                        "package": "-",
                        "qty": uom.round(move.product_qty - covered),
                        "uom": uom.name,
                    },
                )
            )
        return trace
