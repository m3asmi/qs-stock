# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import _, models
from odoo.exceptions import UserError

from .stock_move_line import _scan_mark_error, with_scan_mark_guard


def unscanned_line(line):
    """Une ligne ni scannée, ni « terminée » par un responsable."""
    return not line.barcode_scanned and line.barcode_scan_state != "done_forced"


def line_note_values(line):
    return {
        "product": line.product_id.display_name,
        "lot": line.lot_id.name or "-",
        "package": line.package_id.name or "-",
        "qty": line.qty_picked,
        "uom": line.uom_id.name,
    }


def check_forced(env, trace):
    """Une validation forcée sans scan sur une sortie armée revient au
    responsable du stock (décision du lead du 04/11/2026)."""
    if trace and not env.su and not env.user.has_group("stock.group_stock_manager"):
        raise UserError(
            env._("Scan the pallet: only a stock manager finishes a line without a scan.")
        )


def post_forced_notes(env, trace):
    """La note au bon de chaque ligne finie sans scan : qui, quelle ligne."""
    for picking, values in trace:
        picking.message_post(
            body=env._(
                "Line finished without a scan by %(user)s: %(product)s, lot "
                "%(lot)s, pallet %(package)s, %(qty)s %(uom)s.",
                user=env.user.name,
                **values,
            ),
            subtype_xmlid="mail.mt_note",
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
        04/11/2026). Sans scan exigé, rien ne change."""
        if not self._wms_card_on_its_screen():
            # Refusée à tout utilisateur ; sudo, le chemin serveur de confiance, passe.
            if self.env.su:
                return super().action_todo_next()
            raise _scan_mark_error(self)
        trace = [] if self.env.su else self._wms_forced_trace()
        check_forced(self.env, trace)
        res = super(WizStockBarcodesReadTodo, with_scan_mark_guard(self)).action_todo_next()
        post_forced_notes(self.env, trace)
        return res

    def _wms_forced_trace(self):
        """Ce que « terminée » finit sans scan, lu avant qu'OCA ne réécrive ou
        ne supprime les lignes : (bon, valeurs de la note) par ligne non
        scannée, ou par mouvement d'une carte sans ligne, d'un bon armé. Chaque
        ligne est jugée sur son propre bon : sur l'écran d'un lot, le bon non
        armé n'exige aucun scan.

        En attente, OCA supprime toutes les lignes des mouvements de la carte,
        aux mêmes conditions que ci-dessous : la trace juge alors ces lignes,
        et chaque mouvement sans ligne, quelles que soient les lignes que porte
        la carte (relectures 4 et 6 de la tâche 438)."""
        armed = self._wms_pallet_scan_required
        deletes = (
            self.is_extra_line or not self.is_stock_move_line_origin
        ) and self.env.context.get("barcode_backorder_action") == "pending"
        judged = self.stock_move_ids.move_line_ids if deletes else self.line_ids
        lines = judged.filtered(
            lambda line: unscanned_line(line) and armed(line.picking_id)
        )
        trace = [(line.picking_id, line_note_values(line)) for line in lines]
        if deletes or not self.line_ids:
            moves = self.stock_move_ids
            if deletes:
                moves = moves.filtered(lambda move: not move.move_line_ids)
            trace += [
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
                for move in moves
                if armed(move.picking_id)
            ]
        return trace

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
        seule en a la permission."""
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
