# Copyright (C) 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""The pre-migration to 20.0.3.0.0 drops the generator columns of wms.pallet
only when nothing would be lost.

A fresh install has no such columns: each test adds them back, as a database
of the previous version holds them, inside the test transaction.
"""

import importlib.util
from datetime import datetime
from pathlib import Path

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tools.sql import column_exists

_SCRIPTS = Path(__file__).parents[1] / "migrations" / "20.0.3.0.0"
_COLUMNS = ("barcode_rule_id", "barcode_base")


def _migration(step):
    spec = importlib.util.spec_from_file_location(
        f"wms_pallet_{step}_migrate_3", _SCRIPTS / f"{step}-migrate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


class _PalletCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        category_vals = {"name": "MIG category"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_MIG"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.owner = cls.env["res.partner"].create({"name": "MIG owner"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "MIG product",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")

    def _create_pallet(self):
        return self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": 10,
                "dimension_id": self.dimension.id,
                "reception_datetime": datetime(2026, 8, 20, 8, 0, 0),
            }
        )


class TestMigrationDropBarcodeColumns(_PalletCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.migrate = staticmethod(_migration("pre"))

    def setUp(self):
        super().setUp()
        self.pallet = self._create_pallet()
        self.env.flush_all()
        self.cr = self.env.cr
        self.cr.execute(
            "ALTER TABLE wms_pallet "
            "ADD COLUMN barcode_rule_id integer, ADD COLUMN barcode_base integer"
        )

    def _columns(self):
        return [col for col in _COLUMNS if column_exists(self.cr, "wms_pallet", col)]

    def _name_and_barcode(self):
        self.cr.execute("SELECT name, barcode FROM wms_pallet WHERE id = %s", [self.pallet.id])
        return self.cr.fetchone()

    def _all_names_and_barcodes(self):
        self.cr.execute("SELECT id, name, barcode FROM wms_pallet ORDER BY id")
        return self.cr.fetchall()

    def _generator_values(self):
        self.cr.execute(
            "SELECT barcode_rule_id, barcode_base FROM wms_pallet WHERE id = %s",
            [self.pallet.id],
        )
        return self.cr.fetchone()

    def test_empty_columns_are_dropped_and_pallets_intact(self):
        """C1, I2: empty values, columns dropped, name and barcode unchanged."""
        before = self._name_and_barcode()
        self.cr.execute("UPDATE wms_pallet SET barcode_base = 0")
        self.migrate(self.cr, "20.0.2.0.0")
        self.assertEqual(self._columns(), [])
        self.assertEqual(self._name_and_barcode(), before)

    def test_a_pallet_with_a_base_stops_the_upgrade(self):
        """C2, P1."""
        self.cr.execute("UPDATE wms_pallet SET barcode_base = 7 WHERE id = %s", [self.pallet.id])
        pallets = self._all_names_and_barcodes()
        with self.assertRaisesRegex(
            UserError, r"wms_pallet 20\.0\.3\.0\.0: 1 pallet.*barcode_rule_id, barcode_base"
        ):
            self.migrate(self.cr, "20.0.2.0.0")
        self.assertEqual(self._columns(), list(_COLUMNS))
        self.assertEqual(self._generator_values(), (None, 7))
        self.assertEqual(self._all_names_and_barcodes(), pallets)

    def test_a_pallet_with_a_rule_stops_the_upgrade(self):
        """C3, P1."""
        self.cr.execute(
            "UPDATE wms_pallet SET barcode_rule_id = 1 WHERE id = %s", [self.pallet.id]
        )
        pallets = self._all_names_and_barcodes()
        with self.assertRaisesRegex(UserError, "1 pallet"):
            self.migrate(self.cr, "20.0.2.0.0")
        self.assertEqual(self._columns(), list(_COLUMNS))
        self.assertEqual(self._generator_values(), (1, None))
        self.assertEqual(self._all_names_and_barcodes(), pallets)

    def test_a_fresh_install_is_left_alone(self):
        """P2."""
        self.migrate(self.cr, None)
        self.assertEqual(self._columns(), list(_COLUMNS))


class TestPalletWithoutBarcodeGenerator(_PalletCase):
    """Q1, Q4, C4: no generator on the pallet, its barcode is still its reference."""

    def test_the_generator_fields_are_gone(self):
        pallet_model = self.env["wms.pallet"]
        for field in ("barcode_rule_id", "barcode_base", "generate_type"):
            self.assertNotIn(field, pallet_model._fields)
        self.assertNotIn(
            "barcode.generate.mixin",
            {getattr(cls, "_name", None) for cls in type(pallet_model).__mro__},
        )
        self.assertFalse(
            self.env["ir.model.fields"].search_count(
                [
                    ("model", "=", "wms.pallet"),
                    ("name", "in", ["barcode_rule_id", "barcode_base", "generate_type"]),
                ]
            )
        )

    def test_a_new_pallet_barcode_is_its_reference_and_frozen(self):
        pallet = self._create_pallet()
        self.assertEqual(pallet.barcode, pallet.name)
        with self.assertRaises(ValidationError):
            pallet.barcode = "OTHER-CODE"
