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

    def test_an_existing_lot_keeps_its_date_and_the_pallet_the_file_date(self):
        """As for a listing: a lot found is never modified, the pallet carries the DLC."""
        lot = self.env["stock.lot"].create(
            {
                "name": "LOT-OLD",
                "product_id": self.dated_article.id,
                "expiration_date": datetime(2027, 1, 31),
            }
        )
        record = self._import(
            [
                HEADER,
                self._row(article="ART-IS-3", lot="LOT-OLD", dlc=date(2027, 6, 30)),
            ]
        )
        self.assertEqual(self._line(record, 1).state, "valid")
        record.with_user(self.manager).action_confirm()
        self.assertEqual(lot.expiration_date, datetime(2027, 1, 31))
        pallet_lot = self._line(record, 1).pallet_id.lot_line_ids
        self.assertEqual(pallet_lot.lot_id, lot)
        self.assertEqual(pallet_lot.expiry_date, date(2027, 6, 30))
