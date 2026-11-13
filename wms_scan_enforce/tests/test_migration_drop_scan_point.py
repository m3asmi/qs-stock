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
