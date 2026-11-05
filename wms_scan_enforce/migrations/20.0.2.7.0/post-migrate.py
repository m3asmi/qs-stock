# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les lignes déjà marquées reçoivent le bon de leur marque (tâche 462).

Une marque ne vaut plus un scan, à la validation d'une sortie armée, que prise
sur ce bon (``wms_mark_picking_id``). Avant cette version, une ligne marquée
d'une sortie armée restait sur son bon (gardes de déplacement, hors sudo) : la
ligne marquée d'un bon armé ouvert reçoit donc son bon. Celle d'un bon non
armé reste vide, sa marque ayant été prise hors de la règle armée ; un bon
fait ou annulé n'est pas touché, il n'est plus jamais validé.
"""
import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.wms_scan_enforce.models.stock_move_line import _marked, wms_scan_armed

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    lines = env["stock.move.line"].search(
        [
            ("picking_id.state", "not in", ("done", "cancel")),
            ("wms_mark_picking_id", "=", False),
            "|",
            ("barcode_scanned", "=", True),
            ("barcode_scan_state", "=", "done_forced"),
        ]
    )
    marked = lines.filtered(_marked)
    armed = marked.filtered(lambda line: wms_scan_armed(line.picking_id))
    if armed:
        cr.execute(
            "UPDATE stock_move_line SET wms_mark_picking_id = picking_id WHERE id IN %s",
            [tuple(armed.ids)],
        )
        env["stock.move.line"].invalidate_model(["wms_mark_picking_id"])
    _logger.info(
        "wms_scan_enforce 20.0.2.7.0: %s marked lines on open transfers, %s on "
        "armed exits given their transfer, %s left without one.",
        len(marked),
        len(armed),
        len(marked) - len(armed),
    )
