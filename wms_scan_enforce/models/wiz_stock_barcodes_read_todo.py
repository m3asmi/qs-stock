# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import _, models
from odoo.exceptions import UserError


class WizStockBarcodesReadTodo(models.TransientModel):
    _inherit = "wiz.stock.barcodes.read.todo"

    def operation_quantities(self):
        """Sur une sortie armée d'une société 3PL, « + N » qui ne compte rien
        refuse : pas de palette lue sur l'écran, aucune ligne de cette palette,
        ou sa ligne déjà comptée. ``stock_barcodes`` n'avertirait que d'un manque
        de stock ; le refus dit quoi faire, et rien n'est écrit."""
        if not self._wms_screen_scan_required():
            return super().operation_quantities()
        lines = (self.stock_move_ids | self.line_ids.move_id).move_line_ids
        before = [(line.barcode_scanned, line.qty_picked) for line in lines]
        res = super().operation_quantities()
        if before == [(line.barcode_scanned, line.qty_picked) for line in lines]:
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
        return any(map(self._wms_pallet_scan_required, pickings))

    def _wms_pallet_scan_required(self, picking):
        """Le bon sort sous le scan bloquant : sortie d'un type armé dans une
        société 3PL, la condition de ``_wms_check_scan_points``."""
        return (
            picking.picking_type_code == "outgoing"
            and picking.company_id.wms_3pl
            and picking.picking_type_id.wms_scan_required
        )
