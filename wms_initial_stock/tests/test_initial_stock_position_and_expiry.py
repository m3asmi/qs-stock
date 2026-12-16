# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""The opening stock lands where and as the warehouse rules allow.

The import is the go-live path of every pallet: the position rules of the
warehouse plan (an inactive position takes no new stock) and the expiry date
of the file must hold for what it creates, as for a reception.
"""
from datetime import date, datetime

from odoo.tests import tagged

from .common import HEADER, InitialStockCase


@tagged("-at_install", "post_install")
class TestInitialStockPositionAndExpiry(InitialStockCase):
    def test_an_inactive_position_takes_no_opening_stock(self):
        if "wms_inactive_reason" not in self.env["stock.location"]._fields:
            self.skipTest("wms_warehouse_plan is not installed")
        self.bin_1.wms_inactive_reason = "maintenance"
        record = self._import([HEADER, self._row(location="ISP01")])
        self.assertRejected(record, 1, "inconsistent:", "is inactive")
        line = self._line(record, 1)
        if line.state == "valid":
            record.with_user(self.manager).action_confirm()
        quants = self.env["stock.quant"].search(
            [("location_id", "=", self.bin_1.id), ("quantity", ">", 0)]
        )
        self.assertFalse(
            quants,
            "an inactive position received opening stock (line %s, import %s)"
            % (line.state, record.state),
        )

    def test_a_created_lot_keeps_the_file_expiry_date(self):
        """A dated article: the lot must not be born expired on import day."""
        record = self._import(
            [
                HEADER,
                self._row(article="ART-IS-3", lot="LOT-DLC", dlc=date(2027, 6, 30)),
            ]
        )
        self.assertEqual(self._line(record, 1).state, "valid")
        record.with_user(self.manager).action_confirm()
        lot = self.env["stock.lot"].search(
            [("name", "=", "LOT-DLC"), ("product_id", "=", self.dated_article.id)]
        )
        self.assertEqual(
            lot.expiration_date and lot.expiration_date.date(),
            date(2027, 6, 30),
            "the lot's expiry date is %s, the file says 2027-06-30 (expired flag %s)"
            % (lot.expiration_date, lot.product_expiry_alert),
        )

    def _existing_lot(self, expiry):
        return self.env["stock.lot"].create(
            {
                "name": "LOT-OLD",
                "product_id": self.dated_article.id,
                "expiration_date": expiry,
            }
        )

    def _import_old_lot(self, dlc):
        return self._import(
            [HEADER, self._row(article="ART-IS-3", lot="LOT-OLD", dlc=dlc)]
        )

    def test_a_lot_created_after_the_analysis_warns_at_confirmation(self):
        """The confirmation qualifies again: it reads the lot as it is then."""
        record = self._import_old_lot(date(2027, 6, 30))
        line = self._line(record, 1)
        self.assertFalse(line.wms_warning, "no lot yet at analysis")
        self._existing_lot(datetime(2027, 1, 31))
        record.with_user(self.manager).action_confirm()
        self.assertEqual(line.state, "imported")
        self.assertEqual(line.pallet_id.lot_line_ids.expiry_date, date(2027, 1, 31))
        for fragment in ("LOT-OLD", "2027-01-31", "2027-06-30"):
            self.assertIn(fragment, line.wms_warning or "")

    def test_an_existing_lot_keeps_its_date_on_the_pallet_with_a_warning(self):
        """The FEFO outbound reads the lot's date: the file's other date is not applied."""
        lot = self._existing_lot(datetime(2027, 1, 31))
        record = self._import_old_lot(date(2027, 6, 30))
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid")
        for fragment in ("LOT-OLD", "2027-01-31", "2027-06-30"):
            self.assertIn(fragment, line.wms_warning or "")
        self.assertFalse(line.rejection_reason, "a warning is not a rejection")
        record.with_user(self.manager).action_confirm()
        self.assertEqual(line.state, "imported")
        self.assertIn("2027-06-30", line.wms_warning or "", "the warning stays")
        self.assertEqual(lot.expiration_date, datetime(2027, 1, 31))
        pallet = line.pallet_id
        self.assertEqual(pallet.lot_line_ids.lot_id, lot)
        self.assertEqual(pallet.lot_line_ids.expiry_date, date(2027, 1, 31))
        self.assertEqual(pallet.expiry_date, date(2027, 1, 31))

    def test_an_existing_lot_with_the_file_date_gives_no_warning(self):
        lot = self._existing_lot(datetime(2027, 6, 30))
        record = self._import_old_lot(date(2027, 6, 30))
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid")
        self.assertFalse(line.wms_warning)
        record.with_user(self.manager).action_confirm()
        self.assertFalse(line.wms_warning)
        self.assertEqual(line.pallet_id.lot_line_ids.lot_id, lot)
        self.assertEqual(line.pallet_id.lot_line_ids.expiry_date, date(2027, 6, 30))

    def test_an_existing_lot_without_date_lets_the_pallet_carry_the_file_date(self):
        """Unchanged: a lot without date stays so, the pallet carries the file's date."""
        lot = self._existing_lot(False)
        record = self._import_old_lot(date(2027, 6, 30))
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid")
        self.assertFalse(line.wms_warning)
        record.with_user(self.manager).action_confirm()
        self.assertFalse(lot.expiration_date)
        self.assertEqual(line.pallet_id.lot_line_ids.expiry_date, date(2027, 6, 30))
