# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged

from .common import SecondaryStockCommon


@tagged("post_install", "-at_install")
class TestSecondaryStock(SecondaryStockCommon):
    def _kg(self, lot):
        return self.yarn.with_context(lot_id=lot.id).qty_available

    def test_cm12_acceptance(self):
        """CM-12: lots of 500 kg / 40 bobbins (two lines of 20) and 498 kg /
        41 bobbins; 120 kg and 10 bobbins out of the first, 19 kg and 2 back:
        32 and 41 bobbins left, 399 and 498 kg, never added together."""
        lot_a = self._receive(
            [
                {"kg": 250.0, "lot_name": "LOT-A", "secondary": 20.0},
                {"kg": 250.0, "lot_name": "LOT-A", "secondary": 20.0},
            ]
        ).move_line_ids.lot_id
        lot_b = self._receive(
            [{"kg": 498.0, "lot_name": "LOT-B", "secondary": 41.0}]
        ).move_line_ids.lot_id
        self.assertEqual(len(lot_a), 1)
        delivery = self._deliver([{"kg": 120.0, "lot": lot_a, "secondary": 10.0}])
        self._return(delivery, [{"kg": 19.0, "lot": lot_a, "secondary": 2.0}])

        self.assertEqual(
            self._figures(self._stock(product_id=self.yarn)),
            {
                ("LOT-A", self.stock_location, "Bobbin"): 32.0,
                ("LOT-B", self.stock_location, "Bobbin"): 41.0,
            },
        )
        self.assertEqual(self._kg(lot_a), 399.0)
        self.assertEqual(self._kg(lot_b), 498.0)

    def test_tt25_bobbins_left(self):
        """TT-2.5: 1 000 kg in 200 bobbins, 60 out, 12 back: 152 left."""
        lot = self._receive(
            [{"kg": 1000.0, "lot_name": "LOT-T", "secondary": 200.0}]
        ).move_line_ids.lot_id
        delivery = self._deliver([{"kg": 300.0, "lot": lot, "secondary": 60.0}])
        self._return(delivery, [{"kg": 60.0, "lot": lot, "secondary": 12.0}])
        row = self._stock(lot_id=lot)
        self.assertRecordValues(
            row,
            [
                {
                    "company_id": self.env.company.id,
                    "product_id": self.yarn.id,
                    "location_id": self.stock_location.id,
                    "secondary_uom_id": self.bobbin.id,
                    "quantity": 152.0,
                }
            ],
        )
        self.assertEqual(self._kg(lot), 760.0)

    def test_weight_correction_leaves_bobbins(self):
        """A correction of the received weight leaves the bobbins; a
        correction of the bobbins of the done line changes them."""
        receipt = self._receive(
            [{"kg": 500.0, "lot_name": "LOT-W", "secondary": 40.0}]
        )
        line = receipt.move_line_ids
        line.quantity = 498.0
        self.assertEqual(self._kg(line.lot_id), 498.0)
        self.assertEqual(self._stock(lot_id=line.lot_id).quantity, 40.0)
        line.secondary_uom_qty = 39.0
        self.assertEqual(self._stock(lot_id=line.lot_id).quantity, 39.0)
        self.assertEqual(self._kg(line.lot_id), 498.0)

    def test_one_row_per_location_and_unit(self):
        """Bobbins and cones of one lot are two rows, never one sum; an
        internal transfer moves the bobbins to their new location, a transit
        location counts as stock."""
        lot = self._receive(
            [
                {"kg": 100.0, "lot_name": "LOT-U", "secondary": 10.0},
                {
                    "kg": 40.0,
                    "lot_name": "LOT-U",
                    "secondary": 4.0,
                    "unit": self.cone,
                },
            ]
        ).move_line_ids.lot_id
        shelf = self.env["stock.location"].create(
            {"name": "Shelf 1", "location_id": self.stock_location.id}
        )
        transit = self.env["stock.location"].create(
            {
                "name": "Transit 1",
                "usage": "transit",
                "location_id": self.warehouse.view_location_id.id,
            }
        )
        for dest, kg, bobbins in ((shelf, 30.0, 3.0), (transit, 10.0, 1.0)):
            transfer = self._picking(
                self.warehouse.int_type_id, self.stock_location, dest, kg, bobbins
            )
            self._set_lines(
                transfer.move_ids, [{"kg": kg, "lot": lot, "secondary": bobbins}]
            )
            self._validate(transfer)
        self.assertEqual(
            self._figures(self._stock(lot_id=lot)),
            {
                ("LOT-U", self.stock_location, "Bobbin"): 6.0,
                ("LOT-U", self.stock_location, "Cone"): 4.0,
                ("LOT-U", shelf, "Bobbin"): 3.0,
                ("LOT-U", transit, "Bobbin"): 1.0,
            },
        )

    def test_only_done_lines_and_nonzero_rows(self):
        """A line not done counts nowhere; a lot fully issued leaves no row."""
        receipt = self._picking(
            self.warehouse.in_type_id,
            self.supplier_location,
            self.stock_location,
            100.0,
            10.0,
        )
        self._set_lines(
            receipt.move_ids, [{"kg": 100.0, "lot_name": "LOT-P", "secondary": 10.0}]
        )
        self.assertFalse(self._stock(product_id=self.yarn))
        self._validate(receipt)
        lot = receipt.move_line_ids.lot_id
        self.assertEqual(self._stock(lot_id=lot).quantity, 10.0)
        self._deliver([{"kg": 100.0, "lot": lot, "secondary": 10.0}])
        self.assertFalse(self._stock(lot_id=lot))
        self.assertFalse(self._stock(product_id=self.yarn))

    def test_product_without_lots(self):
        # Odoo 20 has no "none" tracking: False is the untracked product.
        product, bobbin, _cone = self._secondary_product("Untracked yarn", False)
        self._receive([{"kg": 50.0, "secondary": 5.0}], product=product)
        self.assertRecordValues(
            self._stock(product_id=product),
            [
                {
                    "lot_id": False,
                    "location_id": self.stock_location.id,
                    "secondary_uom_id": bobbin.id,
                    "quantity": 5.0,
                }
            ],
        )

    def test_rows_of_the_user_companies_only(self):
        """A row belongs to its location's company; a stock user of one
        company sees none of another's."""
        company_a = self.env.company
        company_b = self.env["res.company"].create({"name": "Secondary Stock B"})
        warehouse_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        )
        self._receive([{"kg": 10.0, "lot_name": "LOT-CA", "secondary": 1.0}])
        self._receive(
            [{"kg": 20.0, "lot_name": "LOT-CB", "secondary": 2.0}],
            warehouse=warehouse_b,
        )
        rows = self._stock(product_id=self.yarn)
        self.assertEqual(
            {(row.lot_id.name, row.company_id, row.location_id) for row in rows},
            {
                ("LOT-CA", company_a, self.stock_location),
                ("LOT-CB", company_b, warehouse_b.lot_stock_id),
            },
        )
        user_a = new_test_user(
            self.env,
            login="ssul_stock_a",
            groups="stock.group_stock_user",
            company_id=company_a.id,
            company_ids=[(6, 0, company_a.ids)],
        )
        seen = (
            self.env["qs.stock.secondary.quantity"]
            .with_user(user_a)
            .search([("product_id", "=", self.yarn.id)])
        )
        self.assertEqual(seen.mapped("lot_id.name"), ["LOT-CA"])

    def test_stock_user_reads_never_writes(self):
        lot = self._receive(
            [{"kg": 500.0, "lot_name": "LOT-R", "secondary": 40.0}]
        ).move_line_ids.lot_id
        row = self._stock(lot_id=lot)
        user = new_test_user(
            self.env, login="ssul_stock_user", groups="stock.group_stock_user"
        )
        Stock = self.env["qs.stock.secondary.quantity"].with_user(user)
        self.assertEqual(Stock.search([("lot_id", "=", lot.id)]), row)
        self.assertEqual(row.with_user(user).quantity, 40.0)
        refused = []
        for name, attempt in (
            ("write", lambda: row.with_user(user).write({"quantity": 1.0})),
            ("create", lambda: Stock.create({"quantity": 1.0})),
            ("unlink", lambda: row.with_user(user).unlink()),
        ):
            try:
                attempt()
            except AccessError:
                refused.append(name)
        self.assertEqual(refused, ["write", "create", "unlink"])
        self.env.invalidate_all()
        self.assertEqual(self._stock(lot_id=lot).quantity, 40.0)

    def test_no_total_across_units(self):
        """Neither the list nor a group adds up the quantity: two rows may
        hold two units."""
        Stock = self.env["qs.stock.secondary.quantity"]
        self.assertIsNone(Stock._fields["quantity"].aggregator)
        arch = self.env.ref(
            "qs_stock_secondary_unit_lot.qs_stock_secondary_quantity_view_list"
        )._get_combined_arch()
        self.assertTrue(arch.xpath("//field[@name='quantity']"))
        self.assertFalse(arch.xpath("//field[@sum or @avg or @aggregator]"))
