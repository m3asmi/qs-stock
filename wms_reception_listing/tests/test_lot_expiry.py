# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le lot créé par un listing porte la DLC du listing.

Sans elle, ``product_expiry`` date le lot du jour de sa création plus la
durée de l'article, et son FEFO (``removal_date``) trie sur cette date
inventée. ``product_expiry`` n'est pas une dépendance de ce module : les
tests sautent sans lui, et la porte l'installe par les modules qui en
dépendent (``wms_initial_stock``).
"""

from datetime import date, datetime

from odoo.tests import tagged

from .common import ReceptionListingCase, make_xlsx

HEADER = [
    "client_ref", "product_ref", "designation", "quantity",
    "pallet_ref", "cartons/palette", "lot", "dlc",
]


@tagged("post_install", "-at_install")
class TestListingLotExpiry(ReceptionListingCase):
    def setUp(self):
        super().setUp()
        if "expiration_date" not in self.env["stock.lot"]._fields:
            self.skipTest("product_expiry n'est pas installé : le lot n'a pas de DLC")
        # Une durée de vie longue : la date déduite du jour ne peut pas
        # tomber sur la DLC du listing.
        self.product_a.write(
            {
                "tracking": "lot",
                "use_expiration_date": True,
                "expiration_time": 400,
                "use_time": 30,
                "removal_time": 10,
                "alert_time": 20,
            }
        )

    def _confirm(self, rows):
        listing = self._import(make_xlsx([HEADER, *rows]), "dlc.xlsx")
        listing.action_confirm()
        return listing

    def _lot(self, name):
        return self.env["stock.lot"].search(
            [("name", "=", name), ("product_id", "=", self.product_a.id)]
        )

    def test_created_lot_carries_the_listing_expiry(self):
        self._confirm(
            [["LE-1", "PA-001", "Produit A", 60, "PAL-LE-1", 60, "L-LE1", date(2027, 3, 31)]]
        )
        lot = self._lot("L-LE1")
        self.assertEqual(len(lot), 1)
        self.assertEqual(lot.expiration_date, datetime(2027, 3, 31))
        # Les dates qu'Odoo en déduit suivent la DLC, pas le jour de création.
        self.assertEqual(lot.use_date, datetime(2027, 3, 1))
        self.assertEqual(lot.removal_date, datetime(2027, 3, 21))
        self.assertEqual(lot.alert_date, datetime(2027, 3, 11))

    def test_fefo_ranks_created_lots_by_listing_expiry(self):
        # Le lot à la DLC la plus lointaine est annoncé et entré le premier :
        # un ordre d'entrée le sortirait d'abord, le FEFO non.
        self._confirm(
            [
                ["LE-2", "PA-001", "Produit A", 10, "PAL-LE-2", 10, "L-LATE", date(2027, 3, 31)],
                ["LE-3", "PA-001", "Produit A", 10, "PAL-LE-3", 10, "L-EARLY", date(2027, 2, 28)],
            ]
        )
        late, early = self._lot("L-LATE"), self._lot("L-EARLY")
        category = self.env["product.category"].create(
            {
                "name": "FEFO",
                "removal_strategy_id": self.env.ref("product_expiry.removal_fefo").id,
            }
        )
        self.product_a.categ_id = category
        stock = self.env.ref("stock.warehouse0").lot_stock_id
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(
            self.product_a, stock, 10, lot_id=late, in_date=datetime(2026, 1, 1)
        )
        Quant._update_available_quantity(
            self.product_a, stock, 10, lot_id=early, in_date=datetime(2026, 6, 1)
        )
        gathered = Quant._gather(self.product_a, stock)
        self.assertEqual(gathered.mapped("lot_id.name"), ["L-EARLY", "L-LATE"])

    def _existing_lot(self, expiry):
        return self.env["stock.lot"].create(
            {"name": "L-OLD", "product_id": self.product_a.id, "expiration_date": expiry}
        )

    def _old_lot_row(self, dlc):
        return ["LE-4", "PA-001", "Produit A", 20, "PAL-LE-4", 20, "L-OLD", dlc]

    def test_existing_lot_keeps_its_own_expiry(self):
        """The FEFO outbound reads the lot's date: the listing's other date is not applied."""
        existing = self._existing_lot(datetime(2027, 6, 30))
        listing = self._import(
            make_xlsx([HEADER, self._old_lot_row(date(2027, 3, 31))]), "dlc.xlsx"
        )
        line = listing.line_ids
        self.assertEqual(line.state, "valid")
        for fragment in ("L-OLD", "2027-06-30", "2027-03-31"):
            self.assertIn(fragment, line.wms_warning or "")
        self.assertFalse(line.rejection_reason, "a warning is not a rejection")
        listing.action_confirm()
        self.assertEqual(line.state, "imported")
        self.assertEqual(self._lot("L-OLD"), existing)
        self.assertEqual(existing.expiration_date, datetime(2027, 6, 30))
        allocation = line.pallet_id.lot_line_ids
        self.assertEqual(allocation.lot_id, existing)
        self.assertEqual(allocation.expiry_date, date(2027, 6, 30))
        self.assertEqual(allocation.announced_expiry_date, date(2027, 6, 30))
        self.assertEqual(line.pallet_id.expiry_date, date(2027, 6, 30))

    def _analysed_old_lot(self, dlc):
        return self._import(make_xlsx([HEADER, self._old_lot_row(dlc)]), "dlc.xlsx")

    def test_lot_created_after_the_analysis_warns_at_confirmation(self):
        """The confirmation reads the lot as it is then, and warns as the analysis would."""
        listing = self._analysed_old_lot(date(2027, 3, 31))
        line = listing.line_ids
        self.assertFalse(line.wms_warning, "no lot yet at analysis")
        self._existing_lot(datetime(2027, 6, 30))
        listing.action_confirm()
        self.assertEqual(line.state, "imported")
        self.assertEqual(line.pallet_id.lot_line_ids.expiry_date, date(2027, 6, 30))
        for fragment in ("L-OLD", "2027-06-30", "2027-03-31"):
            self.assertIn(fragment, line.wms_warning or "")

    def test_lot_date_changed_after_the_analysis_refreshes_the_warning(self):
        lot = self._existing_lot(datetime(2027, 6, 30))
        listing = self._analysed_old_lot(date(2027, 3, 31))
        line = listing.line_ids
        self.assertIn("2027-06-30", line.wms_warning or "")
        lot.expiration_date = datetime(2027, 9, 30)
        listing.action_confirm()
        self.assertEqual(line.pallet_id.lot_line_ids.expiry_date, date(2027, 9, 30))
        self.assertIn("2027-09-30", line.wms_warning or "")
        self.assertNotIn("2027-06-30", line.wms_warning or "")

    def test_existing_lot_with_the_listing_expiry_gives_no_warning(self):
        existing = self._existing_lot(datetime(2027, 3, 31))
        listing = self._confirm([self._old_lot_row(date(2027, 3, 31))])
        line = listing.line_ids
        self.assertEqual(line.state, "imported")
        self.assertFalse(line.wms_warning)
        self.assertEqual(line.pallet_id.lot_line_ids.lot_id, existing)
        self.assertEqual(line.pallet_id.lot_line_ids.expiry_date, date(2027, 3, 31))

    def test_existing_lot_without_expiry_lets_the_pallet_carry_the_listing_one(self):
        """Unchanged: a lot without date stays so, the pallet carries the listing's date."""
        existing = self._existing_lot(False)
        listing = self._confirm([self._old_lot_row(date(2027, 3, 31))])
        line = listing.line_ids
        self.assertFalse(line.wms_warning)
        self.assertFalse(existing.expiration_date)
        self.assertEqual(line.pallet_id.lot_line_ids.expiry_date, date(2027, 3, 31))
