# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""The pre-migration to 20.0.3.0.0 drops the loading scan control point only
when no audit trail would be lost (decision of Rachid, 12 November 2026).

A fresh install has no such columns: each test adds them back, as a database
of the previous version holds them, inside the test transaction, and the
pre-migrate function is called directly: no upgrade context is needed.
"""

import importlib.util
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from psycopg2 import sql

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.sql import column_exists

_SCRIPTS = Path(__file__).parents[1] / "migrations" / "20.0.3.0.0"
_TYPE_COLUMNS = ("wms_scan_point",)
_PICKING_COLUMNS = (
    "wms_scan_handler_user_id",
    "wms_scan_handler_datetime",
    "wms_scan_receptionist_user_id",
    "wms_scan_receptionist_datetime",
)
_STAMP = datetime(2026, 11, 12, 9, 30, 0)


def _migration(step):
    spec = importlib.util.spec_from_file_location(
        f"wms_scan_enforce_{step}_migrate_3", _SCRIPTS / f"{step}-migrate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestMigrationDropScanPoint(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migrate = staticmethod(_migration("pre"))
        cls.picking_type = cls.env.ref("stock.picking_type_out")
        cls.picking = cls.env["stock.picking"].create(
            {"picking_type_id": cls.picking_type.id}
        )

    def setUp(self):
        super().setUp()
        self.env.flush_all()
        self.cr = self.env.cr
        # The columns added below exist only in this uncommitted transaction,
        # which holds them under ACCESS EXCLUSIVE: a real second connection
        # would not see them and would wait for the lock. The fresh cursor of
        # the migration is therefore this transaction, recorded.
        self.log = []
        self._real_fresh_cursor = self.migrate.__globals__["_fresh_cursor"]
        patcher = patch.dict(
            self.migrate.__globals__,
            {"_fresh_cursor": lambda cr: _Recorder(self.cr, self.log, "fresh")},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cr.execute(
            "ALTER TABLE stock_picking_type "
            "ADD COLUMN IF NOT EXISTS wms_scan_point varchar"
        )
        self.cr.execute(
            "ALTER TABLE stock_picking "
            "ADD COLUMN IF NOT EXISTS wms_scan_handler_user_id integer, "
            "ADD COLUMN IF NOT EXISTS wms_scan_handler_datetime timestamp, "
            "ADD COLUMN IF NOT EXISTS wms_scan_receptionist_user_id integer, "
            "ADD COLUMN IF NOT EXISTS wms_scan_receptionist_datetime timestamp"
        )
        # A database of the previous version: every type at the default
        # point, no picking carrying a confirmation.
        self.cr.execute("UPDATE stock_picking_type SET wms_scan_point = 'handler'")
        self.cr.execute(
            "UPDATE stock_picking SET wms_scan_handler_user_id = NULL, "
            "wms_scan_handler_datetime = NULL, "
            "wms_scan_receptionist_user_id = NULL, "
            "wms_scan_receptionist_datetime = NULL"
        )

    def _columns(self):
        return [
            col
            for col in _TYPE_COLUMNS
            if column_exists(self.cr, "stock_picking_type", col)
        ] + [
            col
            for col in _PICKING_COLUMNS
            if column_exists(self.cr, "stock_picking", col)
        ]

    def _values(self):
        """Every value of the five columns, to prove a refusal changed none."""
        self.cr.execute("SELECT id, wms_scan_point FROM stock_picking_type ORDER BY id")
        types = self.cr.fetchall()
        self.cr.execute(
            "SELECT id, wms_scan_handler_user_id, wms_scan_handler_datetime, "
            "wms_scan_receptionist_user_id, wms_scan_receptionist_datetime "
            "FROM stock_picking ORDER BY id"
        )
        return types, self.cr.fetchall()

    def _assert_refused(self, pattern):
        before = self._values()
        with self.assertRaisesRegex(UserError, pattern):
            self.migrate(self.cr, "20.0.2.8.2")
        self.assertEqual(self._columns(), list(_TYPE_COLUMNS + _PICKING_COLUMNS))
        self.assertEqual(self._values(), before)

    def _set_type_point(self, point):
        self.cr.execute(
            "UPDATE stock_picking_type SET wms_scan_point = %s WHERE id = %s",
            [point, self.picking_type.id],
        )

    def _set_picking(self, column, value):
        self.assertIn(column, _PICKING_COLUMNS)
        self.cr.execute(
            sql.SQL("UPDATE stock_picking SET {} = %s WHERE id = %s").format(
                sql.Identifier(column)
            ),
            [value, self.picking.id],
        )

    def test_handler_everywhere_and_no_confirmation_drops_the_columns(self):
        """C1, Q1: every type at handler, one at NULL, nothing confirmed."""
        other = self.env["stock.picking.type"].search(
            [("id", "!=", self.picking_type.id)], limit=1
        )
        self.cr.execute(
            "UPDATE stock_picking_type SET wms_scan_point = NULL WHERE id = %s",
            [other.id],
        )
        self.migrate(self.cr, "20.0.2.8.2")
        self.assertEqual(self._columns(), [])

    def test_a_receptionist_type_stops_the_upgrade(self):
        """C2, P1: a type at receptionist."""
        self._set_type_point("receptionist")
        self._assert_refused(
            r"wms_scan_enforce 20\.0\.3\.0\.0: 1 operation type\(s\).*"
            r"0 transfer\(s\)"
        )

    def test_a_both_points_type_stops_the_upgrade(self):
        """C2, P1: a type at both points."""
        self._set_type_point("both")
        self._assert_refused(r"20\.0\.3\.0\.0: 1 operation type\(s\)")

    def test_a_handler_user_stops_the_upgrade(self):
        """C3, P1: a picking with the handler user only."""
        self._set_picking("wms_scan_handler_user_id", self.env.uid)
        self._assert_refused(r"20\.0\.3\.0\.0: 0 operation type\(s\).*1 transfer\(s\)")

    def test_a_handler_datetime_stops_the_upgrade(self):
        """C3, P1: a picking with the handler datetime only."""
        self._set_picking("wms_scan_handler_datetime", _STAMP)
        self._assert_refused(r"20\.0\.3\.0\.0: 0 operation type\(s\).*1 transfer\(s\)")

    def test_a_receptionist_user_stops_the_upgrade(self):
        """C3, P1: a picking with the receptionist user only."""
        self._set_picking("wms_scan_receptionist_user_id", self.env.uid)
        self._assert_refused(r"20\.0\.3\.0\.0: 0 operation type\(s\).*1 transfer\(s\)")

    def test_a_receptionist_datetime_stops_the_upgrade(self):
        """C3, P1: a picking with the receptionist datetime only."""
        self._set_picking("wms_scan_receptionist_datetime", _STAMP)
        self._assert_refused(r"20\.0\.3\.0\.0: 0 operation type\(s\).*1 transfer\(s\)")

    def test_a_fresh_install_is_left_alone(self):
        """P2: no version, nothing read, nothing dropped."""
        self._set_type_point("both")
        before = self._values()
        self.migrate(self.cr, None)
        self.assertEqual(self._columns(), list(_TYPE_COLUMNS + _PICKING_COLUMNS))
        self.assertEqual(self._values(), before)

    # Test note: neither the lock nor the fresh snapshot can be observed for
    # real here. setUp adds the columns back with ALTER TABLE, which holds
    # ACCESS EXCLUSIVE on both tables until the test is rolled back: pg_locks
    # shows that mode with or without the migration's LOCK, and a second
    # connection neither sees the uncommitted columns nor gets past that
    # lock (test_a_count_blocked_by_the_upgrade_stops_it uses exactly this).
    # A confirmation committed by another worker would need a commit, which
    # a TransactionCase cannot do. What the migration owns is which cursor
    # runs which statement, in which order: the tests below record it.

    def _recorded(self, version="20.0.2.8.2", refused=False):
        """The statements of one run, as (cursor, statement), in order."""
        recorder = _Recorder(self.cr, self.log, "cr")
        if refused:
            with self.assertRaises(UserError):
                self.migrate(recorder, version)
        else:
            self.migrate(recorder, version)
        return self.log

    @staticmethod
    def _locks(log):
        return [query for _cursor, query in log if query.startswith("LOCK TABLE")]

    @staticmethod
    def _first(log, prefix, cursor=None):
        return next(
            i
            for i, (name, query) in enumerate(log)
            if query.startswith(prefix) and cursor in (None, name)
        )

    def test_both_tables_are_locked_before_the_first_count(self):
        """P1: no confirmation written between the count and the drop."""
        log = self._recorded()
        self.assertEqual(
            self._locks(log),
            ['LOCK TABLE "stock_picking_type", "stock_picking" IN EXCLUSIVE MODE'],
        )
        counts = [i for i, (_c, q) in enumerate(log) if q.startswith("SELECT count(*)")]
        self.assertEqual(len(counts), 2)
        self.assertLess(self._first(log, "LOCK TABLE"), counts[0])
        self.assertEqual(self._columns(), [])

    def test_the_counts_read_a_fresh_snapshot_taken_after_the_lock(self):
        """P1: the counts run on the fresh cursor, opened after the lock on
        the upgrade cursor and closed before the drop; none runs on the
        upgrade cursor, whose snapshot predates the lock."""
        log = self._recorded()
        lock = self._first(log, "LOCK TABLE", "cr")
        fresh = [(i, query) for i, (name, query) in enumerate(log) if name == "fresh"]
        self.assertEqual(
            [query for _i, query in fresh[:2]],
            ["SET TRANSACTION READ ONLY", "SET LOCAL lock_timeout = '60s'"],
        )
        self.assertLess(lock, fresh[0][0])
        self.assertEqual(
            [q for _i, q in fresh if q.startswith("SELECT count(*)")],
            [
                "SELECT count(*) FROM stock_picking_type WHERE wms_scan_point "
                "IS NOT NULL AND wms_scan_point != %s",
                'SELECT count(*) FROM stock_picking WHERE "wms_scan_handler_user_id" '
                'IS NOT NULL OR "wms_scan_handler_datetime" IS NOT NULL OR '
                '"wms_scan_receptionist_user_id" IS NOT NULL OR '
                '"wms_scan_receptionist_datetime" IS NOT NULL',
            ],
        )
        self.assertFalse(
            [q for name, q in log if name == "cr" and q.startswith("SELECT count(*)")]
        )
        self.assertEqual(fresh[-1][1], "CLOSE")
        self.assertLess(fresh[-1][0], self._first(log, "ALTER TABLE", "cr"))

    def test_a_refused_upgrade_locked_before_counting(self):
        """P1: the refusal is counted under the lock too, on the fresh cursor."""
        self._set_picking("wms_scan_handler_user_id", self.env.uid)
        log = self._recorded(refused=True)
        self.assertEqual(len(self._locks(log)), 1)
        self.assertLess(
            self._first(log, "LOCK TABLE", "cr"),
            self._first(log, "SELECT count(*)", "fresh"),
        )
        self.assertEqual(log[-1], ("fresh", "CLOSE"))

    def test_a_count_blocked_by_the_upgrade_stops_it(self):
        """A real second connection, blocked by a lock of the upgrade's own
        transaction (here setUp's ALTER TABLE), stops the upgrade after the
        lock timeout instead of waiting for ever, and changes nothing."""
        real = self._real_fresh_cursor
        before = self._values()
        with (
            patch.dict(
                self.migrate.__globals__,
                {"_fresh_cursor": real, "FRESH_LOCK_TIMEOUT": "200ms"},
            ),
            self.assertLogs("odoo.sql_db", "ERROR"),
            self.assertRaisesRegex(UserError, "a lock held by the upgrade itself"),
        ):
            self.migrate(self.cr, "20.0.2.8.2")
        self.assertEqual(self._columns(), list(_TYPE_COLUMNS + _PICKING_COLUMNS))
        self.assertEqual(self._values(), before)

    def test_no_lock_on_a_fresh_install(self):
        """P2: no version, no lock, no fresh cursor."""
        self.assertEqual(self._recorded(version=None), [])

    def test_no_lock_when_no_column_is_left(self):
        """A second run, after the columns are gone, locks and counts nothing."""
        self.migrate(self.cr, "20.0.2.8.2")
        self.assertEqual(self._columns(), [])
        self.log.clear()
        log = self._recorded()
        self.assertEqual(self._locks(log), [])
        self.assertFalse([name for name, _q in log if name == "fresh"])

    def test_only_the_table_with_columns_is_locked(self):
        """The type column already gone: only stock_picking is locked."""
        self.cr.execute("ALTER TABLE stock_picking_type DROP COLUMN wms_scan_point")
        self.assertEqual(
            self._locks(self._recorded()),
            ['LOCK TABLE "stock_picking" IN EXCLUSIVE MODE'],
        )
        self.assertEqual(self._columns(), [])

    def test_only_the_type_table_is_locked_when_the_stamps_are_gone(self):
        """The four stamps already gone: only stock_picking_type is locked."""
        self.cr.execute(
            sql.SQL("ALTER TABLE stock_picking {}").format(
                sql.SQL(", ").join(
                    sql.SQL("DROP COLUMN {}").format(sql.Identifier(col))
                    for col in _PICKING_COLUMNS
                )
            )
        )
        self.assertEqual(
            self._locks(self._recorded()),
            ['LOCK TABLE "stock_picking_type" IN EXCLUSIVE MODE'],
        )
        self.assertEqual(self._columns(), [])


class _Recorder:
    """A cursor that records each statement in ``log`` as (name, statement).

    The ``fresh`` one stands for the migration's own cursor on the test
    transaction: its session statements and its close are recorded only, so
    that the test transaction stays writable and open.
    """

    def __init__(self, cr, log, name):
        self._cr = cr
        self._log = log
        self._name = name

    def execute(self, query, params=None):
        text = query.as_string(self._cr._obj) if hasattr(query, "as_string") else query
        text = " ".join(str(text).split())
        self._log.append((self._name, text))
        if self._name == "fresh" and text.startswith("SET "):
            return None
        return self._cr.execute(query, params)

    def close(self):
        self._log.append((self._name, "CLOSE"))
        if self._name != "fresh":
            self._cr.close()

    def __getattr__(self, name):
        return getattr(self._cr, name)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanPointFieldsGone(TransactionCase):
    def test_no_field_of_the_scan_point_is_left(self):
        """Q1: neither the models nor ir.model.fields know the five fields."""
        self.assertNotIn("wms_scan_point", self.env["stock.picking.type"]._fields)
        for name in _PICKING_COLUMNS:
            self.assertNotIn(name, self.env["stock.picking"]._fields)
        self.assertFalse(
            self.env["ir.model.fields"].search_count(
                [
                    ("model", "in", ["stock.picking", "stock.picking.type"]),
                    ("name", "in", list(_TYPE_COLUMNS + _PICKING_COLUMNS)),
                ]
            )
        )
