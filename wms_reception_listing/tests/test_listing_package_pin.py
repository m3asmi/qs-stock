# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Pin: confirming a reception listing of several lines gives each pallet its
own package, named after it, and creates no other package."""

from datetime import date

from odoo.fields import Command
from odoo.tests import tagged

from .common import ReceptionListingCase, make_xlsx

ROWS = [
    [
        "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
        "cartons/palette", "lot", "dlc",
    ],
    ["PIN-1", "PA-001", "Produit A", 40, "PAL-PIN-1", 40, "L-PIN-1", date(2027, 3, 31)],
    ["PIN-2", "PA-001", "Produit A", 30, "PAL-PIN-2", 30, "L-PIN-2", date(2027, 4, 30)],
    ["PIN-3", "PB-002", "Produit B", 20, "PAL-PIN-3", 20, "L-PIN-3", date(2027, 5, 31)],
    ["PIN-4", "PB-002", "Produit B", 10, "PAL-PIN-4", 10, "L-PIN-4", date(2027, 6, 30)],
]


@tagged("post_install", "-at_install")
class TestListingPackagePin(ReceptionListingCase):
    def test_confirming_gives_each_pallet_one_package_named_after_it(self):
        operator = self.env["res.users"].create(
            {
                "name": "Magasinier colis",
                "login": "pin_listing_operator",
                "group_ids": [Command.set([self.env.ref("stock.group_stock_user").id])],
            }
        )
        listing = self._import(make_xlsx(ROWS), "pin.xlsx").with_user(operator)
        self.assertEqual(len(listing.line_ids), 4)
        packages_before = self.env["stock.package"].search_count([])
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 4)
        self.assertEqual(
            self.env["stock.package"].search_count([]) - packages_before,
            4,
            "exactly one package created per pallet",
        )
        self.assertEqual(len(pallets.package_id), 4, "no package shared")
        for pallet in pallets:
            self.assertTrue(pallet.package_id, pallet.name)
            self.assertEqual(pallet.package_id.name, pallet.name)
            self.assertEqual(
                self.env["wms.pallet"].search([("package_id", "=", pallet.package_id.id)]),
                pallet,
                "the pallet links to its package",
            )
