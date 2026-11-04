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
        du 04/11/2026)."""
        trace = []
        if vals.get("barcode_backorder_action") in _CLOSING_ACTIONS:
            trace = self._wms_uncovered_trace()
            check_forced(self.env, trace)
        result = super().write(vals)
        post_forced_notes(self.env, trace)
        return result

    def _wms_uncovered_trace(self):
        """(bon, valeurs de la note) des mouvements d'une sortie armée dont la
        demande dépasse les lignes scannées ou « terminées » ; rien en sudo."""
        if self.env.su:
            return []
        trace = []
        for move in self:
            if not wms_scan_armed(move.picking_id):
                continue
            covered = sum(
                move.move_line_ids.filtered(
                    lambda line: line.barcode_scanned
                    or line.barcode_scan_state == "done_forced"
                ).mapped("quantity_product_uom")
            )
            if move.product_id.uom_id.compare(covered, move.product_qty) >= 0:
                continue
            trace.append(
                (
                    move.picking_id,
                    {
                        "product": move.product_id.display_name,
                        "lot": "-",
                        "package": "-",
                        "qty": move.product_uom_qty,
                        "uom": move.uom_id.name,
                    },
                )
            )
        return trace
