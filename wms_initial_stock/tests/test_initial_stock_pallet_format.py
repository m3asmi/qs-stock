# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""The optional pallet format column: each line is qualified and created with its format."""
from odoo.fields import Command
from odoo.tests import tagged

from .common import HEADER, InitialStockCase

FORMAT_HEADER = HEADER + ["Format palette"]


@tagged("post_install", "-at_install")
class TestInitialStockPalletFormat(InitialStockCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.euro = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.us = cls.env["wms.pallet.dimension"].create(
            {
                "name": "Américaine 1219x1016",
                "length_mm": 1219,
                "width_mm": 1016,
                "height_mm": 1800,
            }
        )

    def _format_row(self, pallet_format, **values):
        return self._row(**values) + [pallet_format]

    def test_a_line_with_its_format_creates_a_pallet_of_that_format(self):
        # Case and accents do not matter, as for the other references.
        record = self._import(
            [FORMAT_HEADER, self._format_row("  AMERICAINE 1219X1016 ")]
        )
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid", line.rejection_reason)
        self.assertEqual(line.pallet_format, "AMERICAINE 1219X1016")
        self.assertEqual(line.dimension_id, self.us)
        record.action_confirm()
        self.assertEqual(record.pallet_ids.dimension_id, self.us)

    def test_a_location_refusing_the_line_format_rejects_it(self):
        euro_type = self.env["stock.package.type"].create({"name": "Euro reprise"})
        us_type = self.env["stock.package.type"].create({"name": "US reprise"})
        self.euro.wms_package_type_id = euro_type
        self.us.wms_package_type_id = us_type
        euro_only = self.env["stock.storage.category"].create(
            {
                "name": "Euro seulement",
                "capacity_ids": [
                    Command.create({"package_type_id": euro_type.id, "quantity": 4})
                ],
            }
        )
        self._bin("ISU01", self.zone, storage_category_id=euro_only.id)
        record = self._import(
            [
                FORMAT_HEADER,
                self._format_row(self.us.name, location="ISU01"),
                self._format_row("", location="ISU01", lot="LOT-2"),
            ]
        )
        self.assertRejected(record, 1, "inconsistent:", "pallet format")
        self.assertIn(self.us.name, self._line(record, 1).rejection_reason)
        # Found, then refused by the position: the line shows which format.
        self.assertEqual(self._line(record, 1).dimension_id, self.us)
        # The same position takes the Euro pallet of the next line.
        self.assertEqual(self._line(record, 2).state, "valid")
        self.assertEqual(self._line(record, 2).dimension_id, self.euro)

    def test_an_unknown_or_ambiguous_format_rejects_the_line_until_corrected(self):
        self.env["wms.pallet.dimension"].create(
            [
                {"name": "Demi", "length_mm": 800, "width_mm": 600, "height_mm": 1000},
                {"name": "Demi", "length_mm": 600, "width_mm": 400, "height_mm": 1000},
            ]
        )
        record = self._import(
            [
                FORMAT_HEADER,
                self._format_row("FORMAT-NOPE"),
                self._format_row("demi", location="ISP02"),
            ]
        )
        self.assertRejected(record, 1, "inconsistent:", "FORMAT-NOPE")
        self.assertRejected(record, 2, "inconsistent:", "several")
        self.assertFalse(record.line_ids.dimension_id)
        self._line(record, 1).write({"pallet_format": self.us.name})
        self._line(record, 2).write({"pallet_format": False})
        record.action_requalify()
        self.assertEqual(set(record.line_ids.mapped("state")), {"valid"})
        record.action_confirm()
        self.assertEqual(self._line(record, 1).pallet_id.dimension_id, self.us)
        self.assertEqual(self._line(record, 2).pallet_id.dimension_id, self.euro)

    def test_a_generic_format_column_is_ignored(self):
        # « Format » may describe the carton: it never stands for the pallet's.
        record = self._import(
            [FORMAT_HEADER + ["Format"], self._format_row(self.us.name) + ["Carton 12"]]
        )
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid", line.rejection_reason)
        self.assertEqual(line.dimension_id, self.us)

    def test_without_the_column_every_pallet_is_euro(self):
        record = self._import([HEADER, self._row()])
        self.assertEqual(self._line(record, 1).dimension_id, self.euro)
        record.action_confirm()
        self.assertEqual(record.pallet_ids.dimension_id, self.euro)

    def test_an_empty_format_cell_is_euro(self):
        record = self._import([FORMAT_HEADER, self._format_row("")])
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid", line.rejection_reason)
        self.assertFalse(line.pallet_format)
        self.assertEqual(line.dimension_id, self.euro)
        record.action_confirm()
        self.assertEqual(record.pallet_ids.dimension_id, self.euro)
