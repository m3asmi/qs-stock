# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import _, models
from odoo.exceptions import UserError

from .stock_move_line import (
    _scan_mark_error,
    _wms_note_alternative_original_count,
    with_scan_mark_guard,
)


class WizStockBarcodesReadTodo(models.TransientModel):
    _inherit = "wiz.stock.barcodes.read.todo"

    def _wms_card_on_its_screen(self):
        """La carte a un écran, et ses lignes et mouvements sont ceux des bons
        de cet écran, d'où l'écran tire ses cartes (``fill_todo_records``).
        Une carte montée sur d'autres lignes ou mouvements est refusée à tout
        utilisateur à l'écran ; le code serveur sous sudo passe, comme les
        droits d'Odoo. « terminée » supprimerait sinon les réservations d'un
        autre bon."""
        wizard = self.wiz_barcode_id
        if not wizard:
            return False
        # Lot déverrouillé : l'écran n'a ni bon ni lot, OCA n'y tire aucune
        # carte et en masque le bouton ; ses candidats sont tous les mouvements
        # de l'article. Une carte n'y est qu'au responsable (relecture 33,
        # décision du lead du 04/11/2026).
        unlocked = (
            "picking_batch_id" in wizard._fields
            and wizard.picking_mode == "picking_batch"
            and not wizard.picking_id
            and not wizard.picking_batch_id
        )
        if unlocked and not self.env.user.has_group("stock.group_stock_manager"):
            return False
        pickings = wizard._wms_exit_pickings()
        return not (
            self.line_ids - pickings.move_line_ids
            or self.stock_move_ids - pickings.move_ids
        )

    def action_todo_next(self):
        """La carte de l'écran marque ses lignes « done_forced ».

        Sur une sortie armée, une ligne non scannée, ou une carte sans ligne
        (demande non réservée), ne se termine ainsi que par un responsable du
        stock, validation forcée notée au bon (qui, quelle ligne : article, lot,
        palette, quantité) ; l'utilisateur du stock scanne (décision du lead du
        04/11/2026). Sans scan exigé, rien ne change. La règle tient sur ce que
        la carte écrit (``stock_move_line``, ``stock_move``), quelles que soient
        ses lignes et ses mouvements."""
        if not self._wms_card_on_its_screen():
            # Refusée à tout utilisateur ; sudo, le chemin serveur de confiance, passe.
            if self.env.su:
                return super().action_todo_next()
            raise _scan_mark_error(self)
        if self._wms_authorized_issue_backorder():
            # This button records the native residual choice. OCA's normal
            # path would force every card line and reduce the reported pallet
            # reservation to zero before the validated backorder can keep it.
            wizard = self.wiz_barcode_id
            self.state = "done_forced"
            self.stock_move_ids.barcode_backorder_action = "create_backorder"
            wizard.fill_todo_records()
            wizard.determine_todo_action()
            return
        # Le refus tombe après qu'OCA a écrit la carte : un point de
        # sauvegarde l'annule avec lui, comme pour « Forcer ».
        with self.env.cr.savepoint():
            return super(
                WizStockBarcodesReadTodo, with_scan_mark_guard(self)
            ).action_todo_next()

    def _wms_authorized_issue_backorder(self):
        self.ensure_one()
        if self.env.context.get("barcode_backorder_action") != "create_backorder":
            return False
        pickings = self.stock_move_ids.picking_id | self.line_ids.picking_id
        if len(pickings) != 1:
            return False
        picking = pickings
        if picking.picking_type_id.code != "outgoing" or not (
            picking.company_id.wms_3pl and picking.wms_outbound_request_id
        ):
            return False
        reports = self.env["wms.pallet.issue.report"].sudo()
        relevant = reports.browse()
        for line in self.line_ids:
            report = reports._wms_latest_for_package(picking, line.package_id)
            if report and report._wms_move_is_current(picking, line.move_id):
                relevant |= report
        return bool(relevant) and all(
            report.decision_ids
            and report.authorization_ids.filtered(
                lambda auth: auth.picking_id == picking
            )
            and report._wms_issue_short_on(picking)
            for report in relevant
        )

    def action_reset_lines(self):
        # La remise à zéro écrit les lignes de la carte : celle d'un autre bon
        # est refusée, comme « terminée » et « + N » (relecture 29).
        if not self.env.su and not self._wms_card_on_its_screen():
            raise _scan_mark_error(self)
        self.ensure_one()
        _wms_note_alternative_original_count(self.line_ids)
        wizard = self.wiz_barcode_id
        # OCA rebuilds (and deletes) this card in fill_todo_records; keep the
        # screen reference before that rebuild for its final todo selection.
        self.state = "pending"
        self.line_ids.barcode_scan_state = "pending"
        self.line_ids.qty_picked = 0.0
        wizard.action_clean_values()
        wizard.fill_todo_records()
        wizard.determine_todo_action()

    def operation_quantities(self):
        # « + N » marque « scannées » les lignes qu'il compte.
        if not self._wms_card_on_its_screen():
            if self.env.su:
                return self._wms_operation_quantities()
            raise _scan_mark_error(self)
        return with_scan_mark_guard(self)._wms_operation_quantities()

    def _wms_operation_quantities(self):
        """Sur une sortie armée d'une société 3PL, « + N » qui ne compte rien
        refuse : pas de palette lue sur l'écran, aucune ligne de cette palette,
        ou sa ligne déjà comptée. ``stock_barcodes`` n'avertirait que d'un manque
        de stock ; le refus dit quoi faire, et rien n'est écrit.

        La carte pose la marque « scannée » des lignes qu'elle compte : elle
        seule en a la permission. Une ligne neuve compte aussi : OCA y met le
        stock libre de la palette au-delà d'une ligne déjà prélevée
        (``_operation_quantities_new_line``, relecture 13). Refusé, rien ne
        reste, même pour un appelant qui intercepterait l'erreur."""
        if not self._wms_screen_scan_required():
            return super().operation_quantities()
        moves = self.stock_move_ids | self.line_ids.move_id
        wizard = self.wiz_barcode_id
        scanned = wizard.package_id & wizard.wms_scanned_package_id
        if scanned:
            reports = self.env["wms.pallet.issue.report"].sudo()
            for move in moves:
                picking = move.picking_id
                if picking.picking_type_id.code != "outgoing" or not (
                    picking.company_id.wms_3pl
                ):
                    continue
                ancestors = picking | picking._wms_backorder_parents()
                for report in reports.search([
                    ("picking_id", "in", ancestors.ids),
                ]).filtered(
                    lambda candidate: candidate.decision_ids
                    and candidate._wms_move_is_current(picking, move)
                ):
                    active, _approval, _pending = reports._wms_active_chain(
                        picking, report.root_package_id
                    )
                    if scanned in (
                        report.root_package_id
                        | report.planned_package_id | active
                    ):
                        raise UserError(_(
                            "Scan the pallet again to count its photo-approved "
                            "quantity."
                        ))
        before = {
            line: (line.barcode_scanned, line.qty_picked) for line in moves.move_line_ids
        }
        with self.env.cr.savepoint():
            res = super().operation_quantities()
            after = {
                line: (line.barcode_scanned, line.qty_picked)
                for line in moves.move_line_ids
            }
            if before == after:
                raise UserError(_('Scan the pallet before "+ N".'))
        return res

    def _get_operation_quantities_lines(self):
        """Sur une sortie armée d'une société 3PL, « + N » ne compte que les
        lignes de la palette de l'écran.

        ``stock_barcodes`` y compte toutes les lignes du mouvement comme
        scannées, sans palette lue : la validation, qui ne regarde que l'état
        de scan (``stock.picking._wms_check_scan_points``), laissait sortir
        une palette jamais scannée (sonde du 29 octobre 2026). La palette de
        l'écran est celle que la confirmation prend déjà
        (``_get_candidate_line_domain``), et seulement lue d'un code : choisie à
        la main, elle ne compte pas (décision de Rachid du 30 octobre 2026).
        """
        lines = super()._get_operation_quantities_lines()
        if not self._wms_screen_scan_required():
            return lines
        wizard = self.wiz_barcode_id
        pallet = wizard.package_id & wizard.wms_scanned_package_id
        return lines.filtered(lambda line: pallet and line.package_id == pallet)

    def _wms_screen_scan_required(self):
        """La carte est sous le scan bloquant dès qu'un bon de ses mouvements ou
        de l'écran l'est, comme la confirmation, qui juge l'écran entier
        (``_wms_exit_pickings``) : sur un lot où un responsable a passé un bon
        sur un type non armé, une palette choisie à la main n'est comptée sur
        aucune ligne."""
        moves = self.stock_move_ids | self.line_ids.move_id
        pickings = moves.picking_id | self.wiz_barcode_id._wms_exit_pickings()
        return any(picking._wms_exit_scan_required() for picking in pickings)
