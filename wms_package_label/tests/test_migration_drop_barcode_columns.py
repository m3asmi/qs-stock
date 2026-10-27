# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The pre-migration to 20.0.3.0.0 drops the generator columns of
stock.package only when nothing would be lost.

A fresh install has no such columns: each test adds them back, as a database
of the previous version holds them, inside the test transaction.
"""

import importlib.util
from pathlib import Path

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase
from odoo.tools.sql import column_exists

_SCRIPTS = Path(__file__).parents[1] / "migrations" / "20.0.3.0.0"


def _migration(step):
    spec = importlib.util.spec_from_file_location(
        f"wms_package_label_{step}_migrate_3", _SCRIPTS / f"{step}-migrate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


class TestMigrationDropBarcodeColumns(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migrate = staticmethod(_migration("pre"))
        cls.post_migrate = staticmethod(_migration("post"))

    def setUp(self):
        super().setUp()
        self.env.flush_all()
        self.cr = self.env.cr
        self.cr.execute(
            "ALTER TABLE stock_package "
            "ADD COLUMN barcode_rule_id integer REFERENCES barcode_rule(id), "
            "ADD COLUMN barcode_base integer"
        )
        self.package = self.env["stock.package"].create({"name": "MIG-PKG-1"})
        self.env.flush_all()

    def _columns(self):
        return [
            col
            for col in ("barcode_rule_id", "barcode_base")
            if column_exists(self.cr, "stock_package", col)
        ]

    def _module_rule(self, name="Old SSCC"):
        """The SSCC pallet rule as the previous version installed it."""
        rule = self.env["barcode.rule"].create(
            {"name": name, "type": "product", "pattern": "00.........."}
        )
        self.cr.execute("UPDATE barcode_rule SET encoding = 'code128' WHERE id = %s", [rule.id])
        self.env["ir.model.data"].create(
            {
                "module": "wms_package_label",
                "name": "barcode_rule_sscc_pallet",
                "model": "barcode.rule",
                "res_id": rule.id,
                "noupdate": True,
            }
        )
        return rule

    def test_empty_columns_are_dropped(self):
        self.cr.execute("UPDATE stock_package SET barcode_base = 0")
        self.migrate(self.cr, "20.0.2.1.0")
        self.assertEqual(self._columns(), [])

    def test_a_package_with_a_base_stops_the_upgrade(self):
        self.cr.execute(
            "UPDATE stock_package SET barcode_base = 7 WHERE id = %s", [self.package.id]
        )
        with self.assertRaisesRegex(UserError, "1 package"):
            self.migrate(self.cr, "20.0.2.1.0")
        self.assertEqual(self._columns(), ["barcode_rule_id", "barcode_base"])

    def test_a_record_pointing_to_a_code128_rule_stops_the_upgrade(self):
        rule = self._module_rule()
        self.cr.execute(
            "CREATE TABLE wms_mig_probe (rule_id integer REFERENCES barcode_rule(id))"
        )
        self.cr.execute("INSERT INTO wms_mig_probe VALUES (%s)", [rule.id])
        with self.assertRaisesRegex(UserError, "wms_mig_probe.rule_id: 1"):
            self.migrate(self.cr, "20.0.2.1.0")
        self.assertEqual(self._columns(), ["barcode_rule_id", "barcode_base"])

    def test_another_package_column_pointing_to_the_rule_stops_the_upgrade(self):
        rule = self._module_rule()
        self.cr.execute(
            "ALTER TABLE stock_package ADD COLUMN wms_other_rule_id integer "
            "REFERENCES barcode_rule(id)"
        )
        self.cr.execute(
            "UPDATE stock_package SET wms_other_rule_id = %s WHERE id = %s",
            [rule.id, self.package.id],
        )
        with self.assertRaisesRegex(UserError, "stock_package.wms_other_rule_id: 1"):
            self.migrate(self.cr, "20.0.2.1.0")
        self.assertEqual(self._columns(), ["barcode_rule_id", "barcode_base"])

    def test_a_code128_rule_of_someone_else_stops_the_upgrade(self):
        self._module_rule()
        other = self.env["barcode.rule"].create(
            {"name": "Operator rule", "type": "product", "pattern": "99....."}
        )
        self.cr.execute("UPDATE barcode_rule SET encoding = 'code128' WHERE id = %s", [other.id])
        with self.assertRaisesRegex(UserError, "1 barcode rule"):
            self.migrate(self.cr, "20.0.2.1.0")
        self.assertEqual(self._columns(), ["barcode_rule_id", "barcode_base"])

    def test_only_the_module_rule_is_removed_after_the_upgrade(self):
        rule = self._module_rule()
        kept = self.env["barcode.rule"].create(
            {"name": "Kept EAN", "type": "product", "pattern": "21....."}
        )
        self.migrate(self.cr, "20.0.2.1.0")
        self.post_migrate(self.cr, "20.0.2.1.0")
        self.assertFalse(rule.exists())
        self.assertTrue(kept.exists())

    def test_another_external_id_on_the_rule_stops_the_upgrade(self):
        rule = self._module_rule()
        self.env["ir.model.data"].create(
            {
                "module": "wms_mig_other",
                "name": "sscc_rule_alias",
                "model": "barcode.rule",
                "res_id": rule.id,
            }
        )
        with self.assertRaisesRegex(UserError, "wms_mig_other.sscc_rule_alias"):
            self.migrate(self.cr, "20.0.2.1.0")
        self.assertEqual(self._columns(), ["barcode_rule_id", "barcode_base"])

    def test_a_re_encoded_module_rule_is_kept(self):
        rule = self._module_rule()
        self.cr.execute("UPDATE barcode_rule SET encoding = 'any' WHERE id = %s", [rule.id])
        self.migrate(self.cr, "20.0.2.1.0")
        self.post_migrate(self.cr, "20.0.2.1.0")
        self.assertTrue(rule.exists())

    def test_a_fresh_install_is_left_alone(self):
        self.migrate(self.cr, None)
        self.assertEqual(self._columns(), ["barcode_rule_id", "barcode_base"])
