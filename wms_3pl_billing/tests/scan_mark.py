"""Le scan d'un PDA dans les fixtures de facturation.

Depuis la tâche 438, ``wms_scan_enforce`` refuse la marque de scan posée hors de
l'écran : une fixture qui figure un scan passe par la permission de l'écran,
jamais par un relâchement de la garde. Ce module ne dépend pas de
``wms_scan_enforce`` : sans lui, les lignes sont rendues telles quelles.
"""


def screen_scan(records):
    """Les lignes, sous la permission de l'écran de scan quand
    ``wms_scan_enforce`` est sur le chemin des modules."""
    try:
        from odoo.addons.wms_scan_enforce.models.stock_move_line import (
            with_scan_mark_guard,
        )
    except ImportError:
        return records
    return with_scan_mark_guard(records)
