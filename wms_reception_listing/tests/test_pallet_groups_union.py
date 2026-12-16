# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Creating the pallets of several line groups uses Odoo 20's union().

Odoo 20 warns, once per call site, when ``union()`` receives more than one
positional argument: the filter "always" makes every call visible.
"""

import warnings

from odoo.tests import tagged

from .common import ReceptionListingCase, make_xlsx

HEADER = [
    "client_ref", "product_ref", "designation", "quantity",
    "pallet_ref", "cartons/palette", "lot",
]


@tagged("post_install", "-at_install")
class TestPalletGroupsUnion(ReceptionListingCase):
    def test_two_groups_emit_no_union_warning_and_keep_existing_lot(self):
        self.product_a.tracking = "lot"
        existing = self.env["stock.lot"].create(
            {"name": "L-UNION-OLD", "product_id": self.product_a.id}
        )
        listing = self._import(
            make_xlsx(
                [
                    HEADER,
                    ["UN-1", "PA-001", "Produit A", 20, "PAL-UN-1", 20, "L-UNION-OLD"],
                    ["UN-2", "PA-001", "Produit A", 30, "PAL-UN-2", 30, "L-UNION-NEW"],
                ]
            ),
            "union.xlsx",
        )
        self.assertEqual(listing.line_ids.mapped("state"), ["valid", "valid"])
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            listing.action_confirm()
        union_warnings = [w for w in caught if "union()" in str(w.message)]
        self.assertFalse(union_warnings, [str(w.message) for w in union_warnings])

        lines = listing.line_ids.sorted("client_ref")
        self.assertEqual(lines.mapped("state"), ["imported", "imported"])
        pallets = lines.pallet_id
        self.assertEqual(len(pallets), 2)
        self.assertEqual(sorted(pallets.mapped("carton_qty")), [20, 30])
        lots = self.env["stock.lot"].search(
            [
                ("name", "in", ["L-UNION-OLD", "L-UNION-NEW"]),
                ("product_id", "=", self.product_a.id),
            ]
        )
        self.assertEqual(len(lots), 2, "each lot exists once")
        # The lot read before creation is reused, not duplicated.
        self.assertEqual(lines[0].pallet_id.lot_line_ids.lot_id, existing)
        self.assertEqual(lines[1].pallet_id.lot_line_ids.lot_id, lots - existing)
