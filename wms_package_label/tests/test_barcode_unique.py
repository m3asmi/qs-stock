# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Two pallet labels never carry the same code.

The package form shows « Generate Barcode » as soon as a rule is set, base
generated or not: with a base of 0 every package got the same code, and two
labels scanned as one pallet.
"""

from psycopg2 import IntegrityError

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger


class TestBarcodeUnique(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.rule = cls.env.ref("wms_package_label.barcode_rule_sscc_pallet")

    def _packages(self, *names):
        packages = self.env["stock.package"].create([{"name": name} for name in names])
        packages.write({"barcode_rule_id": self.rule.id})
        return packages

    def test_packages_without_base_get_distinct_codes(self):
        packages = self._packages("UNIQ-LBL-1", "UNIQ-LBL-2")
        self.assertEqual(packages.mapped("barcode_base"), [0, 0])
        packages.generate_barcode()
        self.assertTrue(all(packages.mapped("barcode_base")))
        names = packages.mapped("name")
        self.assertEqual(len(set(names)), 2, names)
        self.assertTrue(all(name.startswith("00") for name in names), names)

    def test_code_of_another_package_is_refused(self):
        first, second = self._packages("UNIQ-LBL-3", "UNIQ-LBL-4")
        first.generate_barcode()
        second.barcode_base = first.barcode_base
        with self.assertRaises(UserError):
            second.generate_barcode()
        self.assertEqual(second.name, "UNIQ-LBL-4")

    def test_database_refuses_a_shared_generated_reference(self):
        """What a concurrent generation would write past the search: two rules
        with one pattern, or two transactions that cannot see each other."""
        first, second = self._packages("UNIQ-LBL-6", "UNIQ-LBL-7")
        first.generate_barcode()
        with (
            self.assertRaises(IntegrityError),
            mute_logger("odoo.sql_db"),
            self.env.cr.savepoint(),
        ):
            second.name = first.name
            second.flush_recordset(["name"])

    def test_packages_without_rule_keep_a_free_reference(self):
        packages = self.env["stock.package"].create(
            [{"name": "UNIQ-LBL-FREE"}, {"name": "UNIQ-LBL-FREE"}]
        )
        packages.flush_recordset(["name"])
        self.assertEqual(set(packages.mapped("name")), {"UNIQ-LBL-FREE"})

    def test_regenerating_its_own_code_is_allowed(self):
        package = self._packages("UNIQ-LBL-5")
        package.generate_barcode()
        code = package.name
        package.generate_barcode()
        self.assertEqual(package.name, code)
