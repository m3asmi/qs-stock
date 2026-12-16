# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le numéro d'agrément ONSSA devient une valeur par société.

``onssa_approval_ref`` passe d'une colonne varchar à un champ
``company_dependent`` (jsonb ``{"<id société>": numéro}``). L'ORM convertirait
la colonne par ``USING col::jsonb`` (``orm/fields_textual.py``,
``tools/sql.py:convert_column``), qui échoue sur un numéro qui n'est pas du
JSON. Le script fait donc la conversion lui-même, avant le chargement du
modèle : l'ORM trouve une colonne jsonb et n'y touche plus.

SQL brut, et non l'ORM : à ce stade l'ORM ne sait pas lire l'ancienne colonne.

Société retenue pour chaque numéro non vide : la seule société qui a un
emplacement (``stock.location.wms_zone_category_id``) dans la catégorie ou
l'une de ses sous-catégories ; zéro ou plusieurs, la société principale
(``base.main_company``), et le journal le dit. Un numéro vide reste NULL.
Rejouable : une colonne déjà jsonb est laissée telle quelle.
"""
import json
import logging

from odoo.tools import SQL

_logger = logging.getLogger(__name__)


def _column_type(cr):
    cr.execute(SQL(
        """
        SELECT udt_name FROM information_schema.columns
         WHERE table_name = 'wms_zone_category'
           AND column_name = 'onssa_approval_ref'
        """
    ))
    row = cr.fetchone()
    return row and row[0]


def _main_company_id(cr):
    cr.execute(SQL(
        "SELECT res_id FROM ir_model_data"
        " WHERE module = 'base' AND name = 'main_company'"
    ))
    row = cr.fetchone()
    if row:
        return row[0]
    cr.execute(SQL("SELECT min(id) FROM res_company"))
    return cr.fetchone()[0]


def _location_companies(cr, category_id):
    """Les sociétés des emplacements classés dans la catégorie ou sous elle."""
    cr.execute(SQL(
        """
        SELECT DISTINCT loc.company_id
          FROM stock_location loc
          JOIN wms_zone_category sub ON sub.id = loc.wms_zone_category_id
          JOIN wms_zone_category cat ON cat.id = %s
         WHERE loc.company_id IS NOT NULL
           AND (sub.id = cat.id OR sub.parent_path LIKE cat.parent_path || '%%')
        """,
        category_id,
    ))
    return [row[0] for row in cr.fetchall()]


def convert_approval_ref(cr):
    if _column_type(cr) != "varchar":
        return
    main_company_id = _main_company_id(cr)
    cr.execute(SQL(
        "SELECT id, code, onssa_approval_ref FROM wms_zone_category"
        " WHERE onssa_approval_ref IS NOT NULL"
    ))
    moved = to_main = emptied = 0
    for category_id, code, number in cr.fetchall():
        if not number.strip():
            cr.execute(SQL(
                "UPDATE wms_zone_category SET onssa_approval_ref = NULL WHERE id = %s",
                category_id,
            ))
            emptied += 1
            continue
        companies = _location_companies(cr, category_id)
        if len(companies) == 1:
            company_id = companies[0]
            moved += 1
        else:
            company_id = main_company_id
            to_main += 1
            _logger.info(
                "wms_onssa_ma: approval %s of category %s set on the main company"
                " (%s companies hold locations in it)",
                number, code, len(companies),
            )
        cr.execute(SQL(
            "UPDATE wms_zone_category SET onssa_approval_ref = %s WHERE id = %s",
            json.dumps({str(company_id): number}),
            category_id,
        ))
    cr.execute(SQL(
        "ALTER TABLE wms_zone_category ALTER COLUMN onssa_approval_ref"
        " TYPE jsonb USING onssa_approval_ref::jsonb"
    ))
    _logger.info(
        "wms_onssa_ma: approval numbers made per company: %s on their location"
        " company, %s on the main company, %s empty set to NULL",
        moved, to_main, emptied,
    )


def migrate(cr, version):
    if not version:
        return
    convert_approval_ref(cr)
