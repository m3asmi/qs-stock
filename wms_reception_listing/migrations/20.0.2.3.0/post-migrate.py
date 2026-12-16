# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Les listings confirmés retrouvent leur fichier d'origine.

Avant cette version, la confirmation déplaçait le fichier sur la réception :
le listing le perdait, et la réception ne le montrait pas. Chaque fichier
déplacé revient à son listing, et la réception en reçoit une copie, pièce
jointe ordinaire. Rejouable : une seconde passe ne trouve plus rien.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    restored = env["wms.reception.listing"]._wms_restore_moved_raw_files()
    _logger.info(
        "wms_reception_listing: original file restored on %s listing(s)", len(restored)
    )
