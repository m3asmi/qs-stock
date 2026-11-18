# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models

from .stock_move_line import (
    _check_swap_lock,
    _wms_check_issue_release,
    _marked,
    check_forced,
    mark_counts_on,
    post_forced_notes,
    unmark_lines,
    wms_scan_armed,
    with_issue_cancel_release,
)
from .stock_picking import _EXIT_CONTROL_CHECKED_KEY, with_swap_lock_bypass

# Le choix de reliquat d'``stock_barcodes`` qui clôt la demande du mouvement à
# la validation ; « en attente » la laisse ouverte.
_CLOSING_ACTIONS = ("create_backorder", "skip_backorder")


class StockMove(models.Model):
    _inherit = "stock.move"

    def _action_cancel(self):
        _wms_check_issue_release(
            with_issue_cancel_release(self.move_line_ids)
        )
        return super(StockMove, with_issue_cancel_release(self))._action_cancel()

    # Sur une sortie armée, finir sans scan revient au responsable du stock,
    # noté au bon (décision du lead du 04/11/2026). Deux puits, deux rôles :
    # l'écriture du choix de reliquat tient la carte vide (rien de scanné) ;
    # la validation tient l'abandon de la demande non couverte, quelle que
    # soit l'écriture qui l'a laissée sans couverture.

    def write(self, vals):
        """Clore un mouvement d'une sortie armée dont rien n'est scanné ni
        « terminé » (carte « terminée » sans ligne, écriture directe) revient
        au responsable. Seuls les mouvements dont la décision change sont
        jugés : la réécrire ne clôt rien de plus."""
        if "picking_id" in vals:
            _wms_check_issue_release(
                self.move_line_ids, {"picking_id": vals["picking_id"]}
            )
            # A line under approval keeps its exit, superuser too (backorder aside).
            _check_swap_lock(self.move_line_ids, {"picking_id": vals["picking_id"]})
        if self.env.su:
            return super().write(vals)
        action = vals.get("barcode_backorder_action")
        trace = []
        if action in _CLOSING_ACTIONS:
            empty = self.filtered(
                lambda move: move.barcode_backorder_action != action
                and wms_scan_armed(move.picking_id)
                and not move._wms_covered_qty()
            )
            trace = empty._wms_gap_trace()
            check_forced(self.env, trace)
        result = super().write(vals)
        post_forced_notes(self.env, trace)
        self._wms_unmark_other_products(vals)
        return result

    def _wms_unmark_other_products(self, vals):
        """Une ligne marquée reste sur un mouvement de son article
        (``_mark_holds``) : l'article du mouvement changé, la marque tombe
        (relecture 39, décision du lead du 04/11/2026)."""
        if "product_id" in vals:
            unmark_lines(
                self.move_line_ids.filtered(
                    lambda line: _marked(line) and line.product_id != line.move_id.product_id
                )
            )

    def _merge_moves(self, merge_into=False):
        # Within one exit (core groups by exit), lines may change move under the swap lock.
        across = merge_into and len((self | merge_into).picking_id) > 1
        moves = self if across else with_swap_lock_bypass(self)
        return super(StockMove, moves)._merge_moves(merge_into=merge_into).with_env(self.env)

    def _action_done(self, cancel_backorder=False):
        """Valider sans reliquat (« Pas de reliquat » d'Odoo, ou le choix
        ``skip_backorder`` d'``stock_barcodes``) abandonne la demande que les
        lignes scannées ou « terminées » ne couvrent pas : sur une sortie armée,
        le responsable seul, noté au bon avec l'écart. Avec un reliquat, rien
        n'est abandonné. L'écart se mesure avant la validation, et la note se
        pose après : une validation qui échoue n'en laisse pas (relecture 13)."""
        trace = []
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
        # The exit control of ``stock.picking._action_done``, for callers of the moves alone.
        checked = self.env.cr.cache.setdefault(_EXIT_CONTROL_CHECKED_KEY, set())
        judged = set(self.picking_id.ids) - checked
        self.picking_id.browse(judged)._wms_check_exit_control()
        checked |= judged
        try:
            result = super()._action_done(cancel_backorder=cancel_backorder)
        finally:
            checked -= judged
        post_forced_notes(self.env, trace)
        return result

    def _wms_covered_qty(self):
        """Ce que les lignes scannées ou « terminées » ont prélevé, dans
        l'unité du produit. Une ligne couvre son prélevé, jamais sa
        réservation : un scan partiel laisse ``barcode_scanned`` posé
        (``stock_barcodes`` ``_process_stock_move_line``), et « terminée » finit
        la ligne avec son prélevé (``action_todo_next``). Sur une sortie armée,
        la marque ne compte que prise sur le bon du mouvement ou sur celui dont
        il est le reliquat (``mark_counts_on``)."""
        self.ensure_one()
        return sum(
            line.uom_id._compute_quantity(
                line.qty_picked, self.product_id.uom_id, round=False
            )
            for line in self.move_line_ids
            if mark_counts_on(line, self.picking_id)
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
