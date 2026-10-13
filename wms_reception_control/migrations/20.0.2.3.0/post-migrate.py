# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Aligner la réception sur sa fiche de contrôle (bon d'entrée, 12/10/2026).

Avant cette version, l'immatriculation et le chauffeur saisis sur la fiche
n'étaient jamais reportés sur la réception (`wms_reports`), qui en a ses
propres champs. Désormais la fiche est la source et la réception la suit ;
les réceptions existantes sont alignées ici, une fois.

Même règle qu'à la création d'une fiche : ce que la fiche n'a pas et que la
réception porte, la fiche le reprend ; ensuite la réception prend les valeurs
de la fiche. La température de la fiche est nouvelle : elle est donc reprise
de la réception. Écrit en SQL pour ne pas remettre à zéro les approbations.

Ce que le code fige reste figé (décision du 12 octobre 2026) : une réception
faite ou annulée (INV-134) et une fiche validée ne sont jamais réécrites. Les
paires ainsi laissées divergentes sont comptées dans le journal. Seule
exception : la température de la fiche, colonne nouvelle que rien de figé n'a
jamais portée, est reprise partout.

Sans `wms_reports`, la réception n'a pas ces colonnes : rien à faire.
Rejouable : une seconde passe ne trouve plus aucun écart à corriger.
"""
import logging

from odoo.tools import SQL
from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

# (colonne de la fiche, colonne de la réception, texte ?)
PAIRS = (
    ("truck_plate", "wms_vehicle_plate", True),
    ("driver_name", "wms_driver_name", True),
    ("vehicle_temperature", "wms_temperature", False),
)

FROZEN = SQL("(p.state IN ('done', 'cancel') OR c.state = 'validated')")


def migrate(cr, version):
    if not version:
        return
    pairs = [
        (control, picking, text)
        for control, picking, text in PAIRS
        if column_exists(cr, "stock_picking", picking)
        and column_exists(cr, "wms_reception_control", control)
    ]
    if not pairs:
        return
    for control, picking, text in pairs:
        on_control = SQL.identifier("c", control)
        on_picking = SQL.identifier("p", picking)
        if text:
            missing = SQL("COALESCE(%s, '') = ''", on_control)
            present = SQL("COALESCE(%s, '') <> ''", on_picking)
        else:
            missing = SQL("%s IS NULL", on_control)
            present = SQL("%s IS NOT NULL", on_picking)
        # The control's temperature column is new: no frozen record ever held
        # a value there, so even a frozen control takes the picking's value
        # (its slip would otherwise print 0 °C). Older columns stay frozen.
        allowed = SQL("TRUE") if control == "vehicle_temperature" else SQL(
            "NOT %s", FROZEN
        )
        cr.execute(
            SQL(
                """
                UPDATE wms_reception_control c
                   SET %s = %s
                  FROM stock_picking p
                 WHERE c.picking_id = p.id AND %s AND %s AND %s
                """,
                SQL.identifier(control),
                on_picking,
                missing,
                present,
                allowed,
            )
        )
    differs = SQL(" OR ").join(
        SQL(
            "%s IS DISTINCT FROM %s",
            SQL.identifier("p", picking),
            SQL.identifier("c", control),
        )
        for control, picking, _text in pairs
    )
    cr.execute(
        SQL(
            """
            UPDATE stock_picking p
               SET %s
              FROM wms_reception_control c
             WHERE c.picking_id = p.id AND (%s) AND NOT %s
            """,
            SQL(", ").join(
                SQL("%s = %s", SQL.identifier(picking), SQL.identifier("c", control))
                for control, picking, _text in pairs
            ),
            differs,
            FROZEN,
        )
    )
    cr.execute(
        SQL(
            """
            SELECT COUNT(*)
              FROM stock_picking p
              JOIN wms_reception_control c ON c.picking_id = p.id
             WHERE (%s) AND %s
            """,
            differs,
            FROZEN,
        )
    )
    _logger.info(
        "wms_reception_control: %s frozen reception/control pair(s) left "
        "divergent (picking done or cancelled, or control validated).",
        cr.fetchone()[0],
    )
