# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une marque de scan ne vaut que sur le bon où elle a été posée (relecture
12, décision du lead du 04/11/2026).

Une ligne scannée ou « terminée » sur un autre bon, déplacée vers une sortie
armée (elle, ou son mouvement), y passerait la validation sans scan ni
responsable : refusé hors sudo. Et une ligne du mouvement d'une sortie armée
reste sur le bon de ce mouvement (relecture 15), des deux côtés : ni la ligne
seule, ni son mouvement sans elle (relecture 16), ni à la création (relecture
17) ; restée sur un autre bon,
elle y serait « terminée » sans responsable. Les gestes d'Odoo gardent
la marque sur son bon ou sur son reliquat : la fusion de mouvements (même bon,
même article), le rattachement d'une ligne créée au mouvement de son bon, et
le reliquat, qui passe d'abord ses mouvements sur le bon reliquat, puis leurs
lignes. Le lien de reliquat lui-même ne se pose pas à la main
(``wms_outbound_request``).

Chargé après ``stock_move_line`` et ``stock_move`` : ces écritures enveloppent
les leurs, dans un point de sauvegarde ; refusée, rien ne reste, même pour un
appelant qui intercepterait l'erreur."""

from odoo import api, models
from odoo.exceptions import AccessError

from .stock_move_line import wms_scan_armed


def _marked(line):
    return line.barcode_scanned or line.barcode_scan_state == "done_forced"


def _home_error(env):
    return AccessError(
        env._("A move line of an exit that requires a scan stays on its transfer.")
    )


def _check_on_its_move_transfer(lines):
    """Invariant (relectures 15 et 17) : une ligne du mouvement d'une sortie
    armée est sur le bon de ce mouvement ; la validation et l'écran la jugent
    là."""
    for line in lines:
        picking = line.move_id.picking_id
        if wms_scan_armed(picking) and line.picking_id != picking:
            raise _home_error(lines.env)


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.su:
            return super().create(vals_list)
        with self.env.cr.savepoint():
            lines = super().create(vals_list)
            _check_on_its_move_transfer(lines)
        return lines

    def write(self, vals):
        if self.env.su or not {"move_id", "picking_id"} & vals.keys():
            return super().write(vals)
        # Le bon d'une ligne est celui de son mouvement, sinon le sien.
        homes = {
            line: line.move_id.picking_id or line.picking_id
            for line in self
            if _marked(line)
        }
        with self.env.cr.savepoint():
            result = super().write(vals)
            _check_on_its_move_transfer(self)
            for line, home in homes.items():
                move = line.move_id
                picking = move.picking_id or line.picking_id
                if wms_scan_armed(picking) and not (
                    move and picking == home and move.product_id == line.product_id
                ):
                    raise _home_error(self.env)
        return result


class StockMove(models.Model):
    _inherit = "stock.move"

    def write(self, vals):
        if self.env.su or "picking_id" not in vals:
            return super().write(vals)
        # Tout mouvement qui porte des lignes : ``picking_id`` ne les suit pas,
        # et une ligne restée sur l'ancien bon y serait « terminée » sans
        # responsable (relecture 16).
        homes = {move: move.picking_id for move in self if move.move_line_ids}
        if not homes:
            return super().write(vals)
        with self.env.cr.savepoint():
            result = super().write(vals)
            for move, home in homes.items():
                picking = move.picking_id
                # Le reliquat d'Odoo passe le mouvement sur un bon dont il est
                # le reliquat.
                if (
                    wms_scan_armed(picking)
                    and picking != home
                    and picking.backorder_id != home
                ):
                    raise _home_error(self.env)
        return result
