# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Pin: confirming an initial stock import gives each pallet its own package,
named after it, and creates no other package."""

from odoo.tests import tagged

from .common import HEADER, InitialStockCase


@tagged("post_install", "-at_install")
class TestInitialStockPackagePin(InitialStockCase):
    def test_each_imported_pallet_gets_one_package_named_after_it(self):
        record = self._import(
            [
                HEADER,
                self._row(lot="LOT-PIN-1", location="ISP01"),
                self._row(lot="LOT-PIN-2", location="ISP02", cartons=30, quantity=30),
                self._row(lot="LOT-PIN-3", location="ISP03", cartons=20, quantity=20),
            ]
        )
        self.assertEqual(set(record.line_ids.mapped("state")), {"valid"})
        packages_before = self.env["stock.package"].search_count([])
        record.action_confirm()
        pallets = record.pallet_ids
        self.assertEqual(len(pallets), 3)
        self.assertEqual(
            self.env["stock.package"].search_count([]) - packages_before,
            3,
            "exactly one package created per pallet",
        )
        self.assertEqual(len(pallets.package_id), 3, "no package shared")
        for pallet in pallets:
            self.assertTrue(pallet.package_id, pallet.name)
            self.assertEqual(pallet.package_id.name, pallet.name)
            self.assertEqual(
                self.env["wms.pallet"].search([("package_id", "=", pallet.package_id.id)]),
                pallet,
                "the pallet links to its package",
            )
