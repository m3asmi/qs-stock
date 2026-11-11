# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger
from odoo.tools.barcode import check_barcode_encoding

from odoo.addons.base.tests.common import BaseCommon
from odoo.addons.qs_stock_pallet.models.res_company import sscc_check_digit

PREFIX_A = "0614141"
PREFIX_B = "7610425"


@tagged("post_install", "-at_install")
class TestStockPallet(BaseCommon):
    # Odoo 20.0's BaseCommon runs each test as a user holding only base.group_user: the
    # scenarios run as the administrator, the rights only through with_user().
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write({"qs_gs1_company_prefix": PREFIX_A, "qs_sscc_extension_digit": 1})
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.unit = cls.env.ref("uom.product_uom_unit")
        cls.carton_type = cls.env["stock.package.type"].create(
            {"name": "Carton", "base_weight": 0.2}
        )
        cls.pallet_type = cls.env["stock.package.type"].create(
            {
                "name": "Euro pallet",
                "base_weight": 20.0,
                "qs_is_pallet": True,
                "qs_packages_per_pallet": 60,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Towel",
                "is_storable": True,
                "weight": 0.5,
                "barcode": "5901234123457",
            }
        )
        cls.product_lot = cls.env["product.product"].create(
            {
                "name": "Yarn",
                "is_storable": True,
                "tracking": "lot",
                "weight": 1.25,
                "barcode": "4006381333931",
            }
        )
        cls.stock_user = new_test_user(
            cls.env,
            login="qs_pallet_stock_user",
            groups="stock.group_stock_user,stock.group_tracking_lot",
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_pallet_stock_manager", groups="stock.group_stock_manager"
        )

    # helpers

    def _transfer(self, picking_type, source, destination, product, quantity):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
            }
        )
        self.env["stock.move"].create(
            {
                "product_id": product.id,
                "product_uom_qty": quantity,
                "uom_id": self.unit.id,
                "picking_id": picking.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _receipt(self, product, quantity):
        return self._transfer(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, product, quantity
        )

    def _receipt_in_cartons(self, quantity):
        """A receipt of `quantity` units of the product, one unit per carton."""
        picking = self._receipt(self.product, quantity)
        picking.move_line_ids._split_in_chunk(1, package_type_id=self.carton_type.id)
        return picking

    def _receipt_in_unit(self, unit, quantity):
        """A receipt of `quantity` `unit` of the product, on one move line in that unit."""
        picking = self._receipt(self.product, unit._compute_quantity(quantity, self.unit))
        move = picking.move_ids
        move.move_line_ids.unlink()
        move.write({"uom_id": unit.id, "product_uom_qty": quantity})
        self.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "picking_id": picking.id,
                "product_id": self.product.id,
                "location_id": move.location_id.id,
                "location_dest_id": move.location_dest_id.id,
                "uom_id": unit.id,
                "quantity": quantity,
            }
        )
        return picking

    def _palletize(self, picking, user=None, **vals):
        wizard = (
            self.env["qs.stock.palletize"]
            .with_user(user or self.env.user)
            .create({"picking_id": picking.id, "package_type_id": self.pallet_type.id, **vals})
        )
        action = wizard.action_palletize()
        return self.env["stock.package"].search(action["domain"], order="name")

    def _pallet_in_stock(self, contents):
        pallet = self.env["stock.package"].create({"package_type_id": self.pallet_type.id})
        for product, quantity, lot in contents:
            self.env["stock.quant"]._update_available_quantity(
                product, self.stock_loc, quantity, lot_id=lot, package_id=pallet
            )
        return pallet

    def _render(self, report, records):
        html, _format = self.env["ir.actions.report"]._render_qweb_html(report, records.ids)
        return html.decode() if isinstance(html, bytes) else str(html)

    # 1. SSCC

    def test_sscc_check_digit_known_values(self):
        # Examples of the GS1 General Specifications.
        self.assertEqual(sscc_check_digit("10614141123456789"), 7)
        self.assertEqual(sscc_check_digit("37610425002123456"), 9)

    def test_pallet_named_by_valid_sscc(self):
        pallet = self.env["stock.package"].create({"package_type_id": self.pallet_type.id})
        self.assertEqual(len(pallet.name), 18)
        self.assertTrue(pallet.name.startswith("1" + PREFIX_A))
        self.assertTrue(pallet.valid_sscc)
        self.assertTrue(check_barcode_encoding(pallet.name, "sscc"))
        self.assertEqual(pallet.qs_sscc_company_id, self.company)
        self.assertFalse(pallet.qs_sscc_warning)
        carton = self.env["stock.package"].create({"package_type_id": self.carton_type.id})
        self.assertFalse(carton.valid_sscc)
        self.assertFalse(carton.qs_sscc_company_id)

    def test_exhausted_sscc_refused_without_drawing(self):
        """Prefix A leaves 9 digits to the serial: the last serial 999999999 is drawn, then the
        next pallet of the same transaction is refused and the sequence keeps its next number
        (a standard sequence is not rolled back). Each read of the next number skips the cache,
        which the draw does not refresh."""
        sequence = self.company._qs_sscc_sequence()
        sequence.number_next_actual = 10**9 - 1
        Package = self.env["stock.package"]
        last = Package.create({"package_type_id": self.pallet_type.id})
        self.assertEqual(last.name[8:17], "999999999")
        packages = Package.search_count([])
        with self.assertRaisesRegex(UserError, "are exhausted for the GS1 company prefix"):
            Package.create({"package_type_id": self.pallet_type.id})
        sequence.invalidate_recordset(["number_next_actual"])
        self.assertEqual(sequence.number_next_actual, 10**9)
        self.assertEqual(Package.search_count([]), packages)

    def test_exhausted_date_range_refused_without_drawing(self):
        """With subsequences per date range, the check and the draw take the same range: the
        range of the sequence date is exhausted while today's is not, and the pallet is
        refused without spending a number of that range."""
        sequence = self.company._qs_sscc_sequence()
        sequence.use_date_range = True
        old_range = self.env["ir.sequence.date_range"].create(
            {
                "sequence_id": sequence.id,
                "date_from": "2020-01-01",
                "date_to": "2020-12-31",
                "number_next_actual": 10**9,
            }
        )
        Package = self.env["stock.package"].with_context(ir_sequence_date="2020-06-01")
        with self.assertRaisesRegex(UserError, "are exhausted for the GS1 company prefix"):
            Package.create({"package_type_id": self.pallet_type.id})
        old_range.invalidate_recordset(["number_next_actual"])
        self.assertEqual(old_range.number_next_actual, 10**9)

    def test_duplicate_sscc_refused(self):
        first, second = self.env["stock.package"].create(
            [{"package_type_id": self.pallet_type.id} for _i in range(2)]
        )
        self.assertNotEqual(first.name, second.name)
        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"):
            second.name = first.name
            second.flush_recordset()

    def test_duplicate_explicit_sscc_refused(self):
        sscc = "106141419999999991"
        self.assertTrue(check_barcode_encoding(sscc, "sscc"))
        pallet = self.env["stock.package"].create(
            {"name": sscc, "package_type_id": self.pallet_type.id}
        )
        self.assertEqual(pallet.qs_sscc_company_id, self.company)
        # The SSCC company is not cleared by writing it.
        pallet.qs_sscc_company_id = False
        self.assertEqual(pallet.qs_sscc_company_id, self.company)
        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"):
            self.env["stock.package"].create(
                {"name": sscc, "package_type_id": self.pallet_type.id}
            ).flush_recordset()

    def test_sscc_company_given_on_create_dropped(self):
        """An SSCC company given by a user of another company is not kept: the company whose
        next SSCC the package is named with can still number its pallet."""
        company_b = self.env["res.company"].create(
            {"name": "Pallet Co B", "qs_gs1_company_prefix": PREFIX_B}
        )
        body = "0%s%s" % (PREFIX_B, "1".zfill(16 - len(PREFIX_B)))
        next_sscc_b = body + str(sscc_check_digit(body))
        packages = self.env["stock.package"].with_user(self.stock_user)
        for vals in (
            {"name": "NOT-AN-SSCC", "package_type_id": self.pallet_type.id},
            {"name": next_sscc_b, "package_type_id": self.carton_type.id},
        ):
            with self.subTest(**vals):
                package = packages.create({**vals, "qs_sscc_company_id": company_b.id})
                self.assertFalse(package.sudo().qs_sscc_company_id)
        pallet_b = (
            self.env["stock.package"]
            .with_company(company_b)
            .create({"package_type_id": self.pallet_type.id})
        )
        pallet_b.flush_recordset()
        self.assertEqual(pallet_b.name, next_sscc_b)
        self.assertEqual(pallet_b.qs_sscc_company_id, company_b)

    def test_no_prefix_keeps_native_name_with_message(self):
        self.company.qs_gs1_company_prefix = False
        pallet = self.env["stock.package"].create({"package_type_id": self.pallet_type.id})
        self.assertTrue(pallet.name)
        self.assertFalse(pallet.valid_sscc)
        self.assertFalse(pallet.qs_sscc_company_id)
        self.assertIn("GS1 company prefix", pallet.qs_sscc_warning)
        wizard = self.env["qs.stock.palletize"].create(
            {
                "picking_id": self._receipt(self.product, 1).id,
                "package_type_id": self.pallet_type.id,
            }
        )
        self.assertIn("GS1 company prefix", wizard.sscc_warning)

    # 2. Palletisation by capacity

    def test_receipt_130_cartons_60_per_pallet(self):
        picking = self._receipt_in_cartons(130)
        self.assertEqual(len(picking.move_line_ids.result_package_id), 130)
        pallets = self._palletize(picking, user=self.stock_user)
        self.assertEqual(len(pallets), 3)
        self.assertTrue(all(pallets.mapped("valid_sscc")))
        self.assertEqual(
            sorted(len(p.child_package_dest_ids) for p in pallets), [10, 60, 60]
        )
        # Native nesting once the receipt is done: the cartons are in their pallet.
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(sorted(len(p.child_package_ids) for p in pallets), [10, 60, 60])
        self.assertEqual(pallets.child_package_ids.parent_package_id, pallets)

    def test_quantity_by_native_package_type_capacity(self):
        self.env["uom.uom"].create(
            {
                "name": "Pallet of 60",
                "relative_factor": 60,
                "relative_uom_id": self.unit.id,
                "package_type_id": self.pallet_type.id,
            }
        )
        picking = self._receipt(self.product, 130)
        pallets = self._palletize(picking, mode="quantity")
        self.assertEqual(len(pallets), 3)
        quantities = sorted(
            sum(picking.move_line_ids.filtered(lambda ml, p=p: ml.result_package_id == p)
                .mapped("quantity"))
            for p in pallets
        )
        self.assertEqual(quantities, [10, 60, 60])

        # Two lines of 30 of the same product fill one pallet of 60.
        picking = self._receipt(self.product, 60)
        picking.move_line_ids._split(30, False)
        self.assertEqual(len(picking.move_line_ids), 2)
        pallets = self._palletize(picking, mode="quantity")
        self.assertEqual(len(pallets), 1)
        self.assertEqual(picking.move_line_ids.result_package_id, pallets)

    def test_quantity_line_in_another_unit_within_capacity(self):
        """13 dozen against a pallet of 50 units: what a pallet takes is rounded down in
        dozens, so no pallet holds more than 50 units, and the 156 units are all placed."""
        dozen = self.env.ref("uom.product_uom_dozen")
        self.env["uom.uom"].create(
            {
                "name": "Pallet of 50",
                "relative_factor": 50,
                "relative_uom_id": self.unit.id,
                "package_type_id": self.pallet_type.id,
            }
        )
        picking = self._receipt_in_unit(dozen, 13)
        pallets = self._palletize(picking, mode="quantity")
        per_pallet = sorted(
            sum(
                picking.move_line_ids.filtered(lambda ml, p=p: ml.result_package_id == p)
                .mapped("quantity_product_uom")
            )
            for p in pallets
        )
        for quantity in per_pallet:
            self.assertLessEqual(self.unit.compare(quantity, 50), 0, per_pallet)
        self.assertEqual(self.unit.compare(sum(per_pallet), 156), 0, per_pallet)
        self.assertEqual(len(pallets), 4, per_pallet)
        self.assertFalse(picking.move_line_ids.filtered(lambda ml: not ml.result_package_id))

    def test_quantity_room_follows_stored_and_exact_quantity(self):
        """A product in dozens received on lines in units: a line of 2 units is stored as 0.17
        dozen (rounded up), a line of 1 unit as 0.08 (rounded down). Either way no pallet of 1
        dozen holds more than 1 dozen as stored, nor more than 12 units."""
        dozen = self.env.ref("uom.product_uom_dozen")
        self.env["uom.uom"].create(
            {
                "name": "Pallet of 1 dozen",
                "relative_factor": 12,
                "relative_uom_id": self.unit.id,
                "package_type_id": self.pallet_type.id,
            }
        )
        for line_qty, line_count in ((2, 6), (1, 13)):
            with self.subTest(line_qty=line_qty):
                product = self.env["product.product"].create(
                    {"name": "Socks %s" % line_qty, "is_storable": True, "uom_id": dozen.id}
                )
                picking = self._receipt(product, line_qty * line_count)
                move = picking.move_ids
                move.move_line_ids.unlink()
                self.env["stock.move.line"].create(
                    [
                        {
                            "move_id": move.id,
                            "picking_id": picking.id,
                            "product_id": product.id,
                            "location_id": move.location_id.id,
                            "location_dest_id": move.location_dest_id.id,
                            "uom_id": self.unit.id,
                            "quantity": line_qty,
                        }
                        for _i in range(line_count)
                    ]
                )
                pallets = self._palletize(picking, mode="quantity")
                for pallet in pallets:
                    lines = picking.move_line_ids.filtered(
                        lambda ml, p=pallet: ml.result_package_id == p
                    )
                    stored = sum(lines.mapped("quantity_product_uom"))
                    units = sum(lines.mapped("quantity"))
                    self.assertLessEqual(dozen.compare(stored, 1), 0, (line_qty, stored))
                    self.assertLessEqual(self.unit.compare(units, 12), 0, (line_qty, units))
                self.assertFalse(
                    picking.move_line_ids.filtered(lambda ml: not ml.result_package_id)
                )

    def test_quantity_capacity_below_line_unit_step_refused(self):
        """A pallet holding less than one rounding step of the line's unit is refused, rather
        than a split of zero or an endless loop."""
        self.env["uom.uom"].create(
            {
                "name": "Pallet of 1",
                "relative_factor": 1,
                "relative_uom_id": self.unit.id,
                "package_type_id": self.pallet_type.id,
            }
        )
        thousand = self.env["uom.uom"].create(
            {"name": "Box of 1000", "relative_factor": 1000, "relative_uom_id": self.unit.id}
        )
        picking = self._receipt_in_unit(thousand, 1)
        with self.assertRaisesRegex(UserError, "smallest quantity"):
            self._palletize(picking, mode="quantity")
        self.assertFalse(picking.move_line_ids.result_package_id)

    def test_package_of_another_open_transfer_refused(self):
        first, second = self._receipt(self.product, 1), self._receipt(self.product, 1)
        carton = self.env["stock.package"].create({"package_type_id": self.carton_type.id})
        (first.move_line_ids | second.move_line_ids).result_package_id = carton
        with self.assertRaisesRegex(UserError, "no other open transfer"):
            self._palletize(first)

    def test_wizard_refuses_non_pallet_type(self):
        picking = self._receipt(self.product, 1)
        with self.assertRaisesRegex(UserError, "pallet type"):
            self._palletize(picking, package_type_id=self.carton_type.id)

    # 3. Packing list per pallet

    def test_packing_list_per_pallet(self):
        picking = self._receipt_in_cartons(25)
        pallets = self._palletize(picking, packages_per_pallet=13)
        self.assertEqual(len(pallets), 2)
        picking.move_ids.picked = True
        picking.button_validate()
        packing_lists = picking._qs_pallet_packing_lists()
        self.assertEqual([pl["pallet"] for pl in packing_lists], list(pallets))
        by_count = sorted(packing_lists, key=lambda pl: len(pl["packages"]))
        self.assertEqual([len(pl["packages"]) for pl in by_count], [12, 13])
        for packing in packing_lists:
            cartons = [p["package"] for p in packing["packages"]]
            self.assertEqual(
                set(cartons), set(packing["pallet"].child_package_ids), "its own cartons"
            )
            for package in packing["packages"]:
                self.assertAlmostEqual(package["weight"], 0.7)
        self.assertAlmostEqual(by_count[0]["weight"], 20 + 12 * 0.7)
        self.assertAlmostEqual(by_count[1]["weight"], 20 + 13 * 0.7)
        html = self._render("qs_stock_pallet.action_report_pallet_packing_list", picking)
        self.assertEqual(html.count("qs_packing_list"), 2)
        for pallet in pallets:
            self.assertIn(pallet.name, html)
            for carton in pallet.child_package_ids:
                self.assertIn(carton.name, html)

    def _palletized_delivery(self):
        """A delivery of 4 cartons, 2 per pallet, validated: (delivery, first, second)."""
        self.env["stock.quant"]._update_available_quantity(self.product, self.stock_loc, 4)
        delivery = self._transfer(
            self.warehouse.out_type_id, self.stock_loc, self.customer_loc, self.product, 4
        )
        delivery.move_line_ids._split_in_chunk(1, package_type_id=self.carton_type.id)
        first, second = self._palletize(delivery, packages_per_pallet=2)
        planned = delivery._qs_pallet_packing_lists()
        self.assertEqual([pl["pallet"] for pl in planned], [first, second])
        delivery.move_ids.picked = True
        delivery.button_validate()
        self.assertEqual(delivery.state, "done")
        return delivery, first, second

    @staticmethod
    def _placements(picking):
        """{move line: (pallet, package)} as the packing lists of the transfer show them."""
        return {
            line: (packing["pallet"], package["package"])
            for packing in picking._qs_pallet_packing_lists()
            for package in packing["packages"]
            for line in package["lines"]
        }

    def test_packing_list_of_done_delivery_keeps_its_pallets(self):
        """A carton put on another pallet after the delivery stays on the pallet it left on
        in the delivery's packing list (package history of the lines); an open transfer
        follows the planned pallets."""
        delivery, first, second = self._palletized_delivery()
        moved = first.child_package_ids[:1]
        self.assertTrue(moved)
        # After the delivery, the carton comes back and is put on another pallet.
        back = self._transfer(
            self.warehouse.in_type_id, self.customer_loc, self.stock_loc, self.product, 1
        )
        back.move_line_ids.write({"package_id": moved.id, "result_package_id": moved.id})
        other = self.env["stock.package"].create({"package_type_id": self.pallet_type.id})
        moved.action_put_in_pack(package_id=other.id)
        back.move_ids.picked = True
        back.button_validate()
        self.assertEqual(back.state, "done")
        self.assertEqual(moved.parent_package_id, other)
        self.assertEqual(moved._qs_top_pallet(), other)
        cartons = {
            pl["pallet"]: {p["package"] for p in pl["packages"]}
            for pl in delivery._qs_pallet_packing_lists()
        }
        self.assertEqual(set(cartons), {first, second})
        self.assertIn(moved, cartons[first])
        self.assertEqual([len(cartons[first]), len(cartons[second])], [2, 2])
        self.assertEqual(
            [pl["pallet"] for pl in back._qs_pallet_packing_lists()], list(other)
        )

    def test_packing_list_of_done_delivery_keeps_its_cartons(self):
        """A done line whose result package is changed or cleared after the delivery stays
        listed in the carton and on the pallet recorded at validation."""
        delivery, first, second = self._palletized_delivery()
        before = self._placements(delivery)
        self.assertEqual(len(before), 4)
        on_first = next(line for line, (pallet, _c) in before.items() if pallet == first)
        on_second = next(line for line, (pallet, _c) in before.items() if pallet == second)
        history = (on_first | on_second).package_history_id
        # Afterwards, one line is put in a carton of the other pallet, the other unpacked.
        on_first.result_package_id = before[on_second][1]
        on_second.result_package_id = False
        self.assertEqual((on_first | on_second).package_history_id, history)
        self.assertEqual(self._placements(delivery), before)

    # 4. GS1-128 label

    def test_label_single_product_has_gtin_and_lot(self):
        lot = self.env["stock.lot"].create({"name": "LOT-A1", "product_id": self.product_lot.id})
        pallet = self._pallet_in_stock([(self.product_lot, 40, lot)])
        html = self._render("qs_stock_pallet.action_report_pallet_label", pallet)
        self.assertIn("(00) %s" % pallet.name, html)
        self.assertIn("(02) 04006381333931", html)
        self.assertIn("(37) 40", html)
        self.assertIn("(10) LOT-A1", html)
        self.assertIn("(13) ", html)
        self.assertIn("(3102) 005000", html)

    def test_label_mixed_pallet_has_no_gtin_nor_lot(self):
        lot = self.env["stock.lot"].create({"name": "LOT-B1", "product_id": self.product_lot.id})
        pallet = self._pallet_in_stock([(self.product_lot, 4, lot), (self.product, 6, False)])
        html = self._render("qs_stock_pallet.action_report_pallet_label", pallet)
        self.assertIn("(00) %s" % pallet.name, html)
        self.assertNotIn("(02)", html)
        self.assertNotIn("(10)", html)
        self.assertIn("(3102) 000800", html)

    def test_label_lot_outside_gs1_set_left_out(self):
        lot = self.env["stock.lot"].create({"name": "ÉTÉ", "product_id": self.product_lot.id})
        pallet = self._pallet_in_stock([(self.product_lot, 4, lot)])
        html = self._render("qs_stock_pallet.action_report_pallet_label", pallet)
        self.assertIn("(02) 04006381333931", html)
        self.assertNotIn("(10)", html)

    def test_gs1_prefix_ascii_digits_only(self):
        with self.assertRaises(ValidationError):
            self.company.qs_gs1_company_prefix = "١٢٣٤٥"

    def test_gs1_barcode_value_separators(self):
        package = self.env["stock.package"]
        value = package._qs_gs1_barcode_value(
            [("02", "04006381333931"), ("37", "40"), ("10", "LOT-A1")]
        )
        self.assertEqual(value, "\xf10204006381333931" + "3740\xf1" + "10LOT-A1")

    # 5. Two companies

    def test_two_companies_separate_prefixes_and_sequences(self):
        company_b = self.env["res.company"].create(
            {
                "name": "Pallet Co B",
                "qs_gs1_company_prefix": PREFIX_B,
                "qs_sscc_extension_digit": 3,
            }
        )
        packages = self.env["stock.package"]
        pallets_a = packages.create([{"package_type_id": self.pallet_type.id} for _i in range(2)])
        pallet_b = packages.with_company(company_b).create(
            {"package_type_id": self.pallet_type.id}
        )
        self.assertTrue(pallet_b.valid_sscc)
        self.assertEqual(pallet_b.name[:8], "3" + PREFIX_B)
        self.assertEqual(pallet_b.name[8:17], "000000001")
        self.assertEqual(pallet_b.qs_sscc_company_id, company_b)
        serials_a = [int(p.name[8:17]) for p in pallets_a]
        self.assertEqual(serials_a[1], serials_a[0] + 1)
        self.assertTrue(all(p.name.startswith("1" + PREFIX_A) for p in pallets_a))
        self.assertNotEqual(
            self.company._qs_sscc_sequence(), company_b._qs_sscc_sequence()
        )

    # Rights

    def test_sscc_settings_by_stock_manager_only(self):
        settings = (
            self.env["qs.stock.sscc.settings"]
            .with_user(self.stock_manager)
            .create({"gs1_company_prefix": "123456789", "sscc_extension_digit": 5})
        )
        settings.action_save()
        self.assertEqual(self.company.qs_gs1_company_prefix, "123456789")
        self.assertEqual(self.company.qs_sscc_extension_digit, 5)
        with self.assertRaises(AccessError):
            self.env["qs.stock.sscc.settings"].with_user(self.stock_user).create(
                {"gs1_company_prefix": "1234567"}
            )

    def test_sscc_settings_saved_by_a_non_manager_refused(self):
        """The save itself checks the group, not only the access to the form."""
        settings = (
            self.env["qs.stock.sscc.settings"]
            .with_user(self.stock_user)
            .sudo()
            .create({"gs1_company_prefix": "123456789", "sscc_extension_digit": 5})
        )
        with self.assertRaisesRegex(AccessError, "Only an inventory administrator"):
            settings.with_user(self.stock_user).action_save()
        self.assertEqual(self.company.qs_gs1_company_prefix, PREFIX_A)
        self.assertEqual(self.company.qs_sscc_extension_digit, 1)

    def test_sscc_settings_of_a_company_outside_the_user_refused(self):
        company_b = self.env["res.company"].create(
            {"name": "Pallet Co B", "qs_gs1_company_prefix": PREFIX_B}
        )
        self.assertNotIn(company_b, self.stock_manager.company_ids)
        settings = (
            self.env["qs.stock.sscc.settings"]
            .with_user(self.stock_manager)
            .create({"company_id": company_b.id, "gs1_company_prefix": "123456789"})
        )
        with self.assertRaisesRegex(AccessError, "SSCC settings of this company"):
            settings.action_save()
        self.assertEqual(company_b.qs_gs1_company_prefix, PREFIX_B)

    # Refusals of the palletize wizard: each leaves the transfer without a new package.

    def _assert_palletize_refused(self, picking, message, **vals):
        packages = self.env["stock.package"]
        count = packages.search_count([])
        lines = picking.move_line_ids
        before = [(line.result_package_id, line.quantity) for line in lines]
        cartons = lines.result_package_id
        relations = [(c.parent_package_id, c.package_dest_id) for c in cartons]
        with self.assertRaisesRegex(UserError, message):
            self._palletize(picking, **vals)
        self.assertEqual(packages.search_count([]), count)
        self.assertEqual(picking.move_line_ids, lines)
        self.assertEqual([(line.result_package_id, line.quantity) for line in lines], before)
        self.assertEqual([(c.parent_package_id, c.package_dest_id) for c in cartons], relations)

    def test_palletize_done_or_cancelled_transfer_refused(self):
        cancelled = self._receipt(self.product, 1)
        cancelled.action_cancel()
        self._assert_palletize_refused(cancelled, "done or cancelled")
        done = self._receipt_in_cartons(2)
        done.move_ids.picked = True
        done.button_validate()
        self.assertEqual(done.state, "done")
        self._assert_palletize_refused(done, "done or cancelled")

    def test_palletize_pallet_type_of_another_company_refused(self):
        company_b = self.env["res.company"].create({"name": "Pallet Co B"})
        foreign_type = self.env["stock.package.type"].create(
            {"name": "B pallet", "qs_is_pallet": True, "company_id": company_b.id}
        )
        picking = self._receipt_in_cartons(2)
        self._assert_palletize_refused(
            picking, "transfer's company", package_type_id=foreign_type.id
        )

    def test_palletize_without_packages_per_pallet_refused(self):
        picking = self._receipt_in_cartons(2)
        for size in (0, -1):
            with self.subTest(size=size):
                self._assert_palletize_refused(
                    picking, "number of packages per pallet", packages_per_pallet=size
                )

    def test_palletize_packages_when_there_is_none_refused(self):
        self._assert_palletize_refused(self._receipt(self.product, 2), "no package to palletize")

    def test_palletize_quantities_when_all_is_packed_refused(self):
        self._assert_palletize_refused(
            self._receipt_in_cartons(2), "no unpacked quantity", mode="quantity"
        )

    def test_palletize_quantities_without_capacity_refused(self):
        picking = self._receipt(self.product, 5)
        self._assert_palletize_refused(picking, "has no capacity", mode="quantity")
        self.assertFalse(picking.move_line_ids.result_package_id)

    def test_palletize_with_exhausted_sscc_refused(self):
        """Prefix A leaves 9 digits to the serial: with the sequence past 999999999, the
        wizard creates no pallet, moves no carton and draws no serial."""
        sequence = self.company._qs_sscc_sequence()
        sequence.number_next_actual = 10**9
        picking = self._receipt_in_cartons(2)
        self._assert_palletize_refused(
            picking, "are exhausted for the GS1 company prefix", user=self.stock_user
        )
        sequence.invalidate_recordset(["number_next_actual"])
        self.assertEqual(sequence.number_next_actual, 10**9)
