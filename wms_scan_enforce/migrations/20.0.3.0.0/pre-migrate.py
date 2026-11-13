# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""The loading scan control point leaves (decision of Rachid, 12 November 2026).

The blocking exit scan stays; the handler/receptionist point of the operation
type and the four confirmation stamps of the transfer go. A type at another
point than ``handler``, or a transfer carrying a confirmation, stops the
upgrade with the counts, changing nothing: no audit trail is lost silently.
Otherwise the five columns are dropped; Odoo removes their ``ir.model.fields``
rows at the end of the upgrade, as for any field gone from the code.
The tables still carrying a removed column are locked in EXCLUSIVE mode, which
waits for the writers in flight and blocks every new write until the upgrade
commits. The counts then run on a fresh cursor, whose snapshot is taken after
the lock: the upgrade's own REPEATABLE READ snapshot predates it and would miss
a confirmation committed just before the lock, which the drop would then lose.
"""

import psycopg2.errors
from psycopg2 import sql

from odoo.exceptions import UserError
from odoo.sql_db import db_connect
from odoo.tools.sql import column_exists

# A fresh count that waits this long is blocked by a lock of the upgrade
# itself: stop the upgrade instead of waiting for ever.
FRESH_LOCK_TIMEOUT = "60s"

TYPE_COLUMNS = ("wms_scan_point",)
PICKING_COLUMNS = (
    "wms_scan_handler_user_id",
    "wms_scan_handler_datetime",
    "wms_scan_receptionist_user_id",
    "wms_scan_receptionist_datetime",
)


def _present(cr, table, columns):
    return [col for col in columns if column_exists(cr, table, col)]


def _type_count(cr, present):
    if not present:
        return 0
    cr.execute(
        "SELECT count(*) FROM stock_picking_type "
        "WHERE wms_scan_point IS NOT NULL AND wms_scan_point != %s",
        ["handler"],
    )
    return cr.fetchone()[0]


def _picking_count(cr, present):
    if not present:
        return 0
    cr.execute(
        sql.SQL("SELECT count(*) FROM stock_picking WHERE {}").format(
            sql.SQL(" OR ").join(
                sql.SQL("{} IS NOT NULL").format(sql.Identifier(col)) for col in present
            )
        )
    )
    return cr.fetchone()[0]


def _fresh_cursor(cr):
    """A cursor on a new transaction of the same database (primary, never a
    replica), so that its snapshot is taken at its first query."""
    return db_connect(cr.dbname).cursor()


def _fresh_counts(cr, type_present, picking_present):
    fresh = _fresh_cursor(cr)
    try:
        fresh.execute("SET TRANSACTION READ ONLY")
        fresh.execute(
            sql.SQL("SET LOCAL lock_timeout = {}").format(
                sql.Literal(FRESH_LOCK_TIMEOUT)
            )
        )
        return (
            _type_count(fresh, type_present),
            _picking_count(fresh, picking_present),
        )
    except psycopg2.errors.LockNotAvailable as error:
        raise UserError(
            "wms_scan_enforce 20.0.3.0.0: the scan control point values could "
            "not be counted: a lock held by the upgrade itself blocks the count. "
            "Nothing was changed."
        ) from error
    finally:
        fresh.close()


def migrate(cr, version):
    if not version:
        return
    type_present = _present(cr, "stock_picking_type", TYPE_COLUMNS)
    picking_present = _present(cr, "stock_picking", PICKING_COLUMNS)
    tables = [
        table
        for table, present in (
            ("stock_picking_type", type_present),
            ("stock_picking", picking_present),
        )
        if present
    ]
    if not tables:
        return
    cr.execute(
        sql.SQL("LOCK TABLE {} IN EXCLUSIVE MODE").format(
            sql.SQL(", ").join(sql.Identifier(table) for table in tables)
        )
    )
    types, pickings = _fresh_counts(cr, type_present, picking_present)
    if types or pickings:
        raise UserError(
            f"wms_scan_enforce 20.0.3.0.0: {types} operation type(s) with a scan "
            "control point other than handler (stock_picking_type.wms_scan_point), "
            f"{pickings} transfer(s) with a confirmed scan control point "
            "(stock_picking.wms_scan_handler_user_id, wms_scan_handler_datetime, "
            "wms_scan_receptionist_user_id, wms_scan_receptionist_datetime). "
            "The scan control point is removed: keep the previous version until "
            "these values are archived and cleared."
        )
    for table, columns in (
        ("stock_picking_type", type_present),
        ("stock_picking", picking_present),
    ):
        for column in columns:
            cr.execute(
                sql.SQL("ALTER TABLE {} DROP COLUMN {}").format(
                    sql.Identifier(table), sql.Identifier(column)
                )
            )
