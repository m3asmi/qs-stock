# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Qualifying an initial stock file: every line is checked before anything exists."""
from datetime import date, datetime, timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import HEADER, InitialStockCase, make_xlsx


@tagged("post_install", "-at_install")
class TestInitialStockQualification(InitialStockCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        euro = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.lot_article.id,
                "client_ref": "CP-OLD",
                "dimension_id": euro.id,
                "carton_qty": 10,
            }
        )
        cls.env["res.partner"].create([{"name": "Client Double"}, {"name": "Client Double"}])
        # A chamber whose category the articles may not enter.
        cold = cls.env["wms.zone.category"].create(
            {
                "name": "Reprise froid",
                "code": "IS_COLD",
                "incompatible_category_ids": [Command.set(cls.category.ids)],
            }
        )
        cold_zone = cls.env["stock.location"].create(
            {
                "name": "Chambre froide reprise",
                "location_id": cls.stock_root.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": cold.id,
            }
        )
        cls.cold_bin = cls._bin("ISC01", cold_zone)
        # A position that only takes goods while empty, and already holds some.
        cls.empty_only = cls.env["stock.storage.category"].create(
            {"name": "Reprise vide seulement", "allow_new_product": "empty"}
        )
        cls.full_bin = cls._bin("ISF01", cls.zone, storage_category_id=cls.empty_only.id)
        cls.env["stock.quant"]._update_available_quantity(cls.plain_article, cls.full_bin, 5)
        # An article whose category was emptied after its creation.
        cls.unclassified_article = cls._storable("Article non classé", "ART-IS-4")
        cls.unclassified_article.product_tmpl_id.wms_zone_category_id = False
        cls.consumable = cls.env["product.product"].create(
            {"name": "Fourniture", "default_code": "ART-IS-5", "is_storable": False}
        )

    def test_each_rejection_reason_on_its_own_line(self):
        future = fields.Date.context_today(self.env.user) + timedelta(days=30)
        record = self._import(
            [
                HEADER,
                self._row(),  # 1, valid
                self._row(client=""),
                self._row(client="CLI-NOPE"),
                self._row(client="Client Double"),
                self._row(article=""),  # 5
                self._row(article="ART-NOPE"),
                self._row(location="NOWHERE"),
                self._row(location=self.zone.complete_name),
                self._row(lot=""),
                self._row(article="ART-IS-3", dlc=""),  # 10
                self._row(cartons="abc"),
                self._row(cartons=2.5, quantity=2.5),
                self._row(quantity=10),
                self._row(entry=future),
                self._row(pallet_ref="CP-DUP"),  # 15, valid
                self._row(pallet_ref="cp-dup "),
                self._row(pallet_ref="CP-OLD"),
                self._row(location="ISC01"),
                self._row(article="ART-IS-2", lot="", location="ISF01"),
                self._row(article="ART-IS-4", lot=""),  # 20
                self._row(article="ART-IS-5", lot=""),
                self._row(dlc="31/02/2027"),
            ]
        )
        self.assertEqual(record.state, "analyzed")
        self.assertEqual(self._line(record, 1).state, "valid")
        self.assertEqual(self._line(record, 15).state, "valid")
        expected = {
            2: ("missing:", "client"),
            3: ("inconsistent:", "CLI-NOPE"),
            4: ("inconsistent:", "Client Double"),
            5: ("missing:", "article"),
            6: ("unknown_product:", "ART-NOPE"),
            7: ("inconsistent:", "NOWHERE"),
            8: ("inconsistent:", self.zone.complete_name),
            9: ("missing:", "lot"),
            10: ("missing:", "expiry"),
            11: ("missing:", "Cartons"),
            12: ("missing:", "Cartons"),
            13: ("inconsistent:", "10"),
            14: ("inconsistent:", fields.Date.to_string(future)),
            16: ("duplicate:", "line 15"),
            17: ("duplicate:", "CP-OLD"),
            18: ("inconsistent:", "ISC01"),
            19: ("inconsistent:", "ISF01"),
            20: ("inconsistent:", "sanitary category"),
            21: ("inconsistent:", "ART-IS-5"),
            22: ("missing:", "Expiry Date"),
        }
        for sequence, (prefix, fragment) in expected.items():
            self.assertRejected(record, sequence, prefix, fragment)
        self.assertEqual(record.rejected_count, len(expected))
        self.assertEqual(record.valid_count, 2)

    def test_nothing_is_created_while_a_line_is_rejected(self):
        record = self._import([HEADER, self._row(), self._row(article="ART-NOPE")])
        with self.assertRaises(UserError):
            record.action_confirm()
        self.assertEqual(record.state, "analyzed")
        self.assertFalse(record.line_ids.pallet_id)
        self.assertFalse(
            self.env["wms.pallet"].search(
                [("owner_id", "=", self.owner.id), ("client_ref", "!=", "CP-OLD")]
            )
        )
        self.assertFalse(self.env["stock.move"].search([("reference", "=", record.name)]))

    def test_requalification_after_correction(self):
        record = self._import(
            [
                HEADER,
                self._row(article="ART-NOPE"),
                self._row(location="NOWHERE"),
                self._row(location="ISP03"),
            ]
        )
        self.assertEqual(record.rejected_count, 2)
        with self.assertRaises(UserError):
            self._line(record, 3).write({"location_ref": "ISP02"})
        self._line(record, 1).write({"product_ref": "ART-IS-2"})
        self._line(record, 2).write({"location_ref": "ISP02"})
        record.action_requalify()
        self.assertEqual(set(record.line_ids.mapped("state")), {"valid"})
        self.assertEqual(record.rejected_count, 0)
        self.assertFalse(any(record.line_ids.mapped("rejection_reason")))
        record.action_confirm()
        self.assertEqual(
            record.pallet_ids.mapped("location_id"), self.bin_1 | self.bin_2 | self.bin_3
        )

    def test_a_quantity_above_the_carton_count_is_rejected(self):
        record = self._import([HEADER, self._row(cartons=40, quantity=80)])
        self.assertRejected(record, 1, "inconsistent:", "80")
        self.assertIn("40", self._line(record, 1).rejection_reason)

    def test_a_serial_number_is_imported_once(self):
        serial_article = self._storable("Article à numéro de série", "ART-IS-S", tracking="serial")
        held = self.env["stock.lot"].create({"name": "SN-9", "product_id": serial_article.id})
        self.env["stock.quant"]._update_available_quantity(
            serial_article, self.bin_3, 1, lot_id=held
        )
        serial = {"article": "ART-IS-S", "cartons": 1, "quantity": 1}
        record = self._import(
            [
                HEADER,
                self._row(lot="SN-1", pallet_ref="CP-S1", **serial),
                self._row(lot="SN-1", pallet_ref="CP-S2", location="ISP02", **serial),
                self._row(lot="SN-9", pallet_ref="CP-S3", **serial),
            ]
        )
        self.assertEqual(self._line(record, 1).state, "valid")
        self.assertRejected(record, 2, "duplicate:", "SN-1")
        self.assertRejected(record, 3, "duplicate:", "SN-9")

    def test_a_corrected_pallet_reference_is_kept_without_its_spaces(self):
        record = self._import([HEADER, self._row(article="ART-NOPE", pallet_ref="CP-X")])
        line = self._line(record, 1)
        line.write({"product_ref": "ART-IS-1", "client_pallet_ref": " CP-1 "})
        self.assertEqual(line.client_pallet_ref, "CP-1")
        record.action_requalify()
        record.action_confirm()
        self.assertEqual(record.pallet_ids.client_ref, "CP-1")
        second = self._import([HEADER, self._row(pallet_ref="CP-1", location="ISP02")])
        self.assertRejected(second, 1, "duplicate:", "CP-1")

    def test_confirmation_qualifies_again_against_the_stock_of_the_day(self):
        position = self._bin("ISE02", self.zone, storage_category_id=self.empty_only.id)
        record = self._import([HEADER, self._row(location="ISE02")])
        self.assertEqual(self._line(record, 1).state, "valid")
        # Goods enter the position between the analysis and the confirmation.
        self.env["stock.quant"]._update_available_quantity(self.plain_article, position, 3)
        self.assertFalse(record.action_confirm())
        self.assertRejected(record, 1, "inconsistent:", "ISE02")
        self.assertEqual(record.state, "analyzed")
        self.assertFalse(record.pallet_ids)
        self.assertFalse(self.env["stock.move"].search([("reference", "=", record.name)]))

    def test_location_capacity_counts_the_earlier_lines_of_the_file(self):
        package_type = self.env["stock.package.type"].create({"name": "Euro reprise"})
        self.env.ref("wms_pallet.pallet_dimension_euro").wms_package_type_id = package_type
        one_pallet = self.env["stock.storage.category"].create(
            {
                "name": "Une palette",
                "capacity_ids": [
                    Command.create({"package_type_id": package_type.id, "quantity": 1})
                ],
            }
        )
        self._bin("ISK01", self.zone, storage_category_id=one_pallet.id)
        self._bin("ISE01", self.zone, storage_category_id=self.empty_only.id)
        record = self._import(
            [
                HEADER,
                self._row(location="ISK01"),
                self._row(location="ISK01", lot="LOT-2"),
                self._row(location="ISE01"),
                self._row(location="ISE01", lot="LOT-2"),
            ]
        )
        self.assertEqual(self._line(record, 1).state, "valid")
        self.assertRejected(record, 2, "inconsistent:", "ISK01")
        self.assertEqual(self._line(record, 3).state, "valid")
        self.assertRejected(record, 4, "inconsistent:", "ISE01")

    def test_a_location_refusing_the_pallet_format_rejects_the_line(self):
        euro_type = self.env["stock.package.type"].create({"name": "Euro reprise"})
        half_type = self.env["stock.package.type"].create({"name": "Demi-palette reprise"})
        self.env.ref("wms_pallet.pallet_dimension_euro").wms_package_type_id = euro_type
        half_pallets = self.env["stock.storage.category"].create(
            {
                "name": "Demi-palettes",
                "capacity_ids": [
                    Command.create({"package_type_id": half_type.id, "quantity": 4})
                ],
            }
        )
        self._bin("ISH01", self.zone, storage_category_id=half_pallets.id)
        record = self._import([HEADER, self._row(location="ISH01")])
        self.assertRejected(record, 1, "inconsistent:", "pallet format")
        self.assertIn("ISH01", self._line(record, 1).rejection_reason)

    def test_the_weight_of_earlier_lines_counts_against_a_maximum_weight(self):
        self._storable("Article lourd", "ART-IS-W", weight=1.5)
        hundred_kilos = self.env["stock.storage.category"].create(
            {"name": "100 kg", "max_weight": 100.0}
        )
        self._bin("ISW01", self.zone, storage_category_id=hundred_kilos.id)
        heavy = {"article": "ART-IS-W", "lot": "", "location": "ISW01"}
        # 40 units of 1.5 kg: 60 kg each, one fits, two do not.
        record = self._import(
            [
                HEADER,
                self._row(pallet_ref="CP-W1", **heavy),
                self._row(pallet_ref="CP-W2", **heavy),
            ]
        )
        self.assertEqual(self._line(record, 1).state, "valid")
        self.assertRejected(record, 2, "inconsistent:", "ISW01")

    def test_an_existing_pallet_received_another_hour_of_the_entry_day_is_a_duplicate(self):
        first = self._import([HEADER, self._row()])
        first.action_confirm()
        pallet = first.pallet_ids
        # Received at 09:00 on the entry day, not at the noon of an import.
        pallet.reception_datetime = datetime(2026, 9, 10, 9, 0)
        second = self._import([HEADER, self._row()])
        self.assertRejected(second, 1, "duplicate:", pallet.name)

    def test_identical_rows_without_pallet_reference_are_duplicates(self):
        record = self._import([HEADER, self._row(), self._row()])
        self.assertEqual(self._line(record, 1).state, "valid")
        self.assertRejected(record, 2, "duplicate:", "line 1")
        # Two real pallets of the same lot, place and day: each one gets its
        # client pallet reference.
        self._line(record, 2).write({"client_pallet_ref": "CP-2"})
        record.action_requalify()
        self.assertEqual(set(record.line_ids.mapped("state")), {"valid"})
        record.action_confirm()
        self.assertEqual(len(record.pallet_ids), 2)

    def test_an_unreadable_value_stays_rejected_until_corrected(self):
        record = self._import(
            [
                HEADER,
                self._row(value="abc"),
                self._row(
                    article="ART-IS-2", lot="", location="ISP02", dlc="31/02/2027"
                ),
            ]
        )
        self.assertRejected(record, 1, "missing:", "Declared Value")
        self.assertRejected(record, 2, "missing:", "Expiry Date")
        record.action_requalify()
        self.assertRejected(record, 1, "missing:", "Declared Value")
        self.assertRejected(record, 2, "missing:", "Expiry Date")
        self._line(record, 1).write({"declared_value": 1500.0})
        self._line(record, 2).write({"expiry_date": date(2027, 2, 28)})
        record.action_requalify()
        self.assertEqual(set(record.line_ids.mapped("state")), {"valid"})
        record.action_confirm()
        self.assertEqual(self._line(record, 1).pallet_id.declared_value, 1500.0)
        self.assertEqual(self._line(record, 2).pallet_id.expiry_date, date(2027, 2, 28))

    def test_missing_columns_refuse_the_file(self):
        header = [column for column in HEADER if column not in ("Emplacement", "Date d'entrée")]
        record = self.env["wms.initial.stock.import"].with_user(self.manager).create(
            {"file": make_xlsx([header, ["CLI-IS-1", "ART-IS-1", "LOT-1"]]), "filename": "x.xlsx"}
        )
        with self.assertRaisesRegex(UserError, "Location") as caught:
            record.action_analyze()
        self.assertIn("Entry Date", str(caught.exception))
        self.assertEqual(record.state, "draft")
        self.assertFalse(record.line_ids)

    def test_csv_with_other_headers_is_read_like_a_listing(self):
        header = [
            "Code client",
            "Code article",
            "N° lot",
            "Date de péremption",
            "Location",
            "Nb cartons",
            "Qty",
            "Date de réception",
            "Valeur",
            "Palette",
        ]
        record = self._import(
            [header, ["CLI-IS-1", "ART-IS-1", "LOT-9", "30/06/2027", "ISP01", "12", "12",
                      "01/09/2026", "", "CP-9"]],
            filename="stock.csv",
        )
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid", line.rejection_reason)
        self.assertEqual(line.expiry_date, date(2027, 6, 30))
        self.assertEqual(line.entry_date, date(2026, 9, 1))
        self.assertEqual(line.client_pallet_ref, "CP-9")

    def test_file_limits_of_the_listing_apply(self):
        # Configuration parameters require administrative access in tests.
        self.env["ir.config_parameter"].sudo().set_str("wms_reception_listing.max_bytes", "64")
        with self.assertRaises(UserError):
            self._import([HEADER] + [self._row() for _index in range(5)], filename="big.csv")
