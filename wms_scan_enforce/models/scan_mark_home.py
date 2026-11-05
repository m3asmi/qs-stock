# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une marque de scan ne vaut que sur le bon où elle a été posée (relecture
12, décision du lead du 04/11/2026).

Une ligne scannée ou « terminée » qui quitte, hors de l'écran, le bon où la
marque a été prise la perd, sauf vers son reliquat (relecture 22,
``stock_move_line``) ; son mouvement qui quitte ce bon aussi. Et une ligne du
mouvement d'une sortie armée reste sur le bon de ce mouvement (relecture 15),
des deux côtés : ni la ligne seule, ni son mouvement sans elle (relecture 16),
ni à la création (relecture 17) ; restée sur un autre bon, elle y serait
« terminée » sans responsable. Les gestes d'Odoo gardent la marque sur son bon
ou sur son reliquat : la fusion de mouvements (même bon, même article), et le
reliquat, qui passe d'abord ses mouvements sur le bon reliquat, puis leurs
lignes. Le lien de reliquat lui-même ne se pose pas à la main
(``wms_outbound_request``).

Chargé après ``stock_move_line`` et ``stock_move`` : ces écritures enveloppent
les leurs, dans un point de sauvegarde ; refusée, rien ne reste, même pour un
appelant qui intercepterait l'erreur."""

from odoo import api, models
from odoo.exceptions import AccessError

from .stock_move_line import _marked, _scan_mark_allowed, unmark_lines, wms_scan_armed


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
            # Nommés, pour que le responsable sache quoi remettre en place
            # (relecture 30, décision du lead du 04/11/2026).
            raise AccessError(
                lines.env._(
                    "A move line of an exit that requires a scan stays on its "
                    "transfer: the line %(line)s is on %(line_picking)s, its move "
                    "on %(picking)s.",
                    line=line.display_name,
                    line_picking=line.picking_id.name or "-",
                    picking=picking.name,
                )
            )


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
        # Une ligne marquée qui quitte son bon perd sa marque (relecture 22,
        # ``stock_move_line``) : il reste à tenir l'invariant.
        with self.env.cr.savepoint():
            result = super().write(vals)
            _check_on_its_move_transfer(self)
        return result


class StockMove(models.Model):
    _inherit = "stock.move"

    def write(self, vals):
        if self.env.su or not {"picking_id", "product_id"} & vals.keys():
            return super().write(vals)
        # Tout mouvement qui porte des lignes : ``picking_id`` ne les suit pas,
        # et une ligne restée sur l'ancien bon y serait « terminée » sans
        # responsable (relecture 16).
        homes = {}
        if "picking_id" in vals:
            homes = {move: move.picking_id for move in self if move.move_line_ids}
        if not homes:
            result = super().write(vals)
            self._wms_unmark_other_products(vals)
            return result
        with self.env.cr.savepoint():
            result = super().write(vals)
            for move, home in homes.items():
                picking = move.picking_id
                # Le reliquat d'Odoo passe le mouvement sur un bon dont il est
                # le reliquat, du même type ; un reliquat armé depuis d'un bon
                # non armé n'en est plus un pour la marque (relecture 31).
                if picking == home or (
                    picking.backorder_id == home
                    and wms_scan_armed(picking) == wms_scan_armed(home)
                ):
                    continue
                if wms_scan_armed(picking):
                    raise _home_error(self.env)
                # Ailleurs, ses lignes marquées quittent le bon où la marque a
                # été prise : elle tombe (relecture 22).
                if wms_scan_armed(home) and not _scan_mark_allowed(move):
                    unmark_lines(move.move_line_ids.filtered(_marked))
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
