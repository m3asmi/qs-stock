# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""The level labels of a rack or a chamber, printed on the core label sheet.

One label per level, carrying the code the scan resolves: what is checked is
the data handed to the core location label report, not the PDF.
"""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestLevelLabelsPrint(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        category = neutral_zone_categories(cls.env)[0]
        cls.chamber = cls.Location.create(
            {
                "name": "Chambre LB",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "LB",
                "wms_chamber_type": "storage",
                "wms_wall_position": 3,
                "wms_zone_category_id": category.id,
            }
        )
        storage_category = cls.env["stock.storage.category"].create(
            {"name": "Level label position", "allow_new_product": "mixed"}
        )
        # Two racks of ten levels: E10 proves the levels are in numeric order.
        cls.env["wms.location.generator"].create(
            {
                "chamber_id": cls.chamber.id,
                "rack_start": 1,
                "rack_count": 2,
                "level_count": 10,
                "depth_to": 3,
                "storage_category_id": storage_category.id,
            }
        )._wms_generate()
        cls.rack = cls.Location.search(
            [("location_id", "=", cls.chamber.id), ("name", "=", "LB-R01")]
        )

    def _codes(self, data):
        return [label["barcode_value"] for label in data["labels"]]

    def test_rack_one_label_per_level_with_the_scanned_code(self):
        data = self.Location._wms_level_label_report_data(self.rack)
        codes = self._codes(data)
        self.assertEqual(codes, ["LB-R01-E%d" % level for level in range(1, 11)])
        for label in data["labels"]:
            bins = self.Location._wms_level_bins(label["barcode_value"])
            self.assertEqual(len(bins), 3, label["barcode_value"])
            self.assertEqual(bins.location_id, self.rack)
            self.assertEqual(
                self.Location._wms_level_label(bins), label["barcode_value"]
            )
            self.assertEqual(label["name"], label["barcode_value"])
            self.assertEqual(label["barcode_text"], label["barcode_value"])
        # The core location label sheet, unchanged.
        self.assertEqual(data["label_template"], "stock.location_barcode_4x7_label")
        self.assertEqual(data["layout"], {"rows": 7, "columns": 4})

    def test_chamber_prints_every_rack(self):
        codes = self._codes(self.Location._wms_level_label_report_data(self.chamber))
        self.assertEqual(
            codes,
            ["LB-R01-E%d" % level for level in range(1, 11)]
            + ["LB-R02-E%d" % level for level in range(1, 11)],
        )

    def test_action_returns_the_core_label_report(self):
        action = self.rack._wms_action_print_level_labels()
        self.assertEqual(action["report_name"], "product.report_product_label_pdf")
        self.assertEqual(len(action["data"]["labels"]), 10)

    def test_location_without_level_refused(self):
        with self.assertRaises(UserError):
            self.Location._wms_level_label_report_data(
                self.env.ref("stock.stock_location_customers")
            )

    def test_ambiguous_rack_name_refused(self):
        # A rack named like another answers no scan: its labels are not printed.
        other_chamber = self.chamber.copy(
            {"name": "Chambre LX", "wms_chamber_code": "LX"}
        )
        self.env["wms.location.generator"].create(
            {
                "chamber_id": other_chamber.id,
                "rack_start": 1,
                "rack_count": 1,
                "level_count": 1,
                "depth_to": 1,
                "storage_category_id": self.rack.child_ids[:1].storage_category_id.id,
            }
        )._wms_generate()
        other_chamber.child_ids.name = "LB-R01"
        with self.assertRaisesRegex(UserError, "LB-R01-E1"):
            self.Location._wms_level_label_report_data(self.rack)
