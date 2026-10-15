# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import json

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon

SHIRT_ASSORTMENT = [("S", 1), ("M", 2), ("L", 2), ("XL", 1)]
SHOE_ASSORTMENT = [("38", 2), ("39", 3), ("40", 3), ("41", 2), ("42", 2)]


@tagged("post_install", "-at_install")
class TestStockPackAssortment(BaseCommon):
    # Odoo 20.0's BaseCommon runs each test as a user holding only base.group_user: the
    # scenarios run as the administrator, the rights only through with_user().
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.customer = cls.env["res.partner"].create({"name": "Garment Buyer"})
        # Weights in kg and lengths in mm, the units Odoo reads them in by default.
        cls.carton_type = cls.env["stock.package.type"].create(
            {
                "name": "Carton 600x400x300",
                "base_weight": 0.6,
                "packaging_length": 600,
                "width": 400,
                "height": 300,
            }
        )
        cls.size = cls._attribute("Size", ["S", "M", "L", "XL"])
        cls.color = cls._attribute("Color", ["Red", "Blue"])
        cls.shoe_size = cls._attribute("Shoe Size", ["38", "39", "40", "41", "42"])
        cls.shirt = cls._template("Shirt", cls.size)
        cls.tshirt = cls._template("T-shirt", cls.color, cls.size)
        cls.shoe = cls._template("Shoe", cls.shoe_size, weight=0.9)
        cls.stock_user = new_test_user(
            cls.env,
            login="qs_assortment_stock_user",
            groups="stock.group_stock_user,stock.group_tracking_lot",
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_assortment_stock_manager", groups="stock.group_stock_manager"
        )

    # helpers

    @classmethod
    def _attribute(cls, name, values):
        return cls.env["product.attribute"].create(
            {"name": name, "value_ids": [Command.create({"name": value}) for value in values]}
        )

    @classmethod
    def _template(cls, name, *attributes, weight=0.0, tracking=False):
        template = cls.env["product.template"].create(
            {
                "name": name,
                "is_storable": True,
                "tracking": tracking,
                "attribute_line_ids": [
                    Command.create(
                        {
                            "attribute_id": attribute.id,
                            "value_ids": [Command.set(attribute.value_ids.ids)],
                        }
                    )
                    for attribute in attributes
                ],
            }
        )
        template.product_variant_ids.weight = weight
        return template

    @staticmethod
    def _variant(template, *names):
        return template.product_variant_ids.filtered(
            lambda p: set(p.product_template_attribute_value_ids.mapped("name")) == set(names)
        )

    def _assortment(self, template, quantities, code, **vals):
        """An assortment of `template`: quantities [(value name or names, quantity)]."""
        values = template.attribute_line_ids.product_template_value_ids
        lines = []
        for names, quantity in quantities:
            names = names if isinstance(names, tuple) else (names,)
            line_values = values.filtered(lambda v, n=names: v.name in n)
            lines.append(
                Command.create({"value_ids": [Command.set(line_values.ids)], "quantity": quantity})
            )
        return self.env["qs.stock.pack.assortment"].create(
            {
                "code": code,
                "name": code,
                "product_tmpl_id": template.id,
                "package_type_id": self.carton_type.id,
                "line_ids": lines,
                **vals,
            }
        )

    def _stock(self, product, quantity, lot=None):
        self.env["stock.quant"]._update_available_quantity(
            product, self.stock_loc, quantity, lot_id=lot
        )

    def _transfer(self, picking_type, source, destination, quantities):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "partner_id": self.customer.id,
                "origin": "SO-TEST-1",
            }
        )
        self.env["stock.move"].create(
            [
                {
                    "product_id": product.id,
                    "product_uom_qty": quantity,
                    "uom_id": product.uom_id.id,
                    "picking_id": picking.id,
                    "location_id": source.id,
                    "location_dest_id": destination.id,
                }
                for product, quantity in quantities.items()
            ]
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _delivery(self, quantities, in_stock=True):
        if in_stock:
            for product, quantity in quantities.items():
                self._stock(product, quantity)
        return self._transfer(
            self.warehouse.out_type_id, self.stock_loc, self.customer_loc, quantities
        )

    def _shirts(self, cartons):
        """{variant: quantity} of `cartons` full shirt cartons."""
        return {
            self._variant(self.shirt, size): quantity * cartons
            for size, quantity in SHIRT_ASSORTMENT
        }

    def _pack(self, picking, assortment, user=None):
        wizard = (
            self.env["qs.stock.assortment.pack"]
            .with_user(user or self.env.user)
            .create({"picking_id": picking.id, "assortment_id": assortment.id})
        )
        return wizard.action_pack()

    @staticmethod
    def _contents(entry):
        return [(row["product"], row["quantity"]) for row in entry["rows"]]

    def _render(self, report, records):
        html, _format = self.env["ir.actions.report"]._render_qweb_html(report, records.ids)
        return html.decode() if isinstance(html, bytes) else str(html)

    # 1. Textile: 200 S, 400 M, 400 L, 200 XL in cartons of 1 S, 2 M, 2 L, 1 XL

    def test_textile_200_full_cartons(self):
        quantities = self._shirts(200)
        delivery = self._delivery(quantities)
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        self.assertEqual(assortment.pieces_per_carton, 6)
        action = self._pack(delivery, assortment, user=self.stock_user)
        self.assertEqual(action["res_model"], "stock.package")
        self.assertEqual(len(json.loads(json.dumps(action["domain"]))[0][2]), 200)
        packing = delivery._qs_packing_list()
        self.assertEqual(packing["carton_count"], 200)
        self.assertEqual(packing["quantity"], 1200)
        expected = [(self._variant(self.shirt, size), qty) for size, qty in SHIRT_ASSORTMENT]
        for number, entry in enumerate(packing["cartons"], 1):
            self.assertEqual((entry["number"], entry["total"]), (number, 200))
            self.assertTrue(entry["complete"])
            self.assertEqual(self._contents(entry), expected)
        # Every unit is in a carton, one native package per carton, the reservation intact.
        self.assertFalse(delivery.move_line_ids.filtered(lambda ml: not ml.result_package_id))
        self.assertEqual(len(delivery.move_line_ids.result_package_id), 200)
        self.assertEqual(
            {move.product_id: move.quantity for move in delivery.move_ids}, quantities
        )
        self.assertEqual(set(delivery.move_ids.mapped("state")), {"assigned"})
        self.assertEqual(delivery.qs_carton_count, 200)
        self.assertFalse(delivery.qs_carton_warning)

    # 2 and 3. Leather: 120 pairs in cartons of 12, then 5 pairs of 40 more; weights

    def test_leather_10_cartons_then_flagged_rest(self):
        pairs = {"38": 20, "39": 30, "40": 30, "41": 20, "42": 20}
        shoes = {size: self._variant(self.shoe, size) for size in pairs}
        for size, quantity in pairs.items():
            self._stock(shoes[size], quantity)
        demand = dict(pairs, **{"40": 35})
        delivery = self._delivery({shoes[s]: q for s, q in demand.items()}, in_stock=False)
        assortment = self._assortment(
            self.shoe, SHOE_ASSORTMENT, "SHOE12", partner_id=self.customer.id
        )
        self._pack(delivery, assortment, user=self.stock_user)
        packing = delivery._qs_packing_list()
        self.assertEqual(packing["carton_count"], 10)
        self.assertTrue(all(entry["complete"] for entry in packing["cartons"]))
        self.assertFalse(delivery.qs_carton_warning)
        full = [entry["carton"] for entry in packing["cartons"]]

        # 5 more pairs of 40: the full cartons stay, the rest goes in one flagged carton.
        self._stock(shoes["40"], 5)
        delivery.action_assign()
        action = self._pack(delivery, assortment, user=self.stock_user)
        self.assertEqual(action["tag"], "display_notification")
        self.assertIn("10 full cartons and 1 incomplete", action["params"]["message"])
        self.assertEqual(action["params"]["next"]["res_model"], "stock.package")
        json.dumps(action)  # sent as is to the web client
        packing = delivery._qs_packing_list()
        self.assertEqual(packing["carton_count"], 11)
        self.assertEqual([entry["carton"] for entry in packing["cartons"][:10]], full)
        rest = packing["cartons"][10]
        self.assertFalse(rest["complete"])
        self.assertEqual(self._contents(rest), [(shoes["40"], 5)])
        delivery.invalidate_recordset(["qs_carton_warning"])
        self.assertIn(rest["carton"].name, delivery.qs_carton_warning)

        # 0.9 kg a pair, 0.6 kg a carton.
        self.assertAlmostEqual(packing["cartons"][0]["net_weight"], 10.8)
        self.assertAlmostEqual(packing["cartons"][0]["gross_weight"], 11.4)
        self.assertAlmostEqual(rest["net_weight"], 4.5)
        self.assertAlmostEqual(rest["gross_weight"], 5.1)
        self.assertAlmostEqual(packing["net_weight"], 112.5)
        self.assertAlmostEqual(packing["gross_weight"], 10 * 11.4 + 5.1)

        # A third run doubles nothing: the same cartons, the same lines.
        lines = delivery.move_line_ids
        self._pack(delivery, assortment)
        self.assertEqual(delivery.move_line_ids, lines)
        self.assertEqual(
            [entry["carton"] for entry in delivery._qs_packing_list()["cartons"]],
            [entry["carton"] for entry in packing["cartons"]],
        )

    # 4. An assortment without color on a template in two colors

    def test_assortment_without_color_forms_cartons_color_by_color(self):
        stock = {"Red": 2, "Blue": 1}
        quantities = {
            self._variant(self.tshirt, color, size): quantity * stock[color]
            for color in stock
            for size, quantity in SHIRT_ASSORTMENT
        }
        delivery = self._delivery(quantities)
        assortment = self._assortment(self.tshirt, SHIRT_ASSORTMENT, "TS6")
        self.assertEqual(assortment.repeat_attribute_ids, self.color)
        self._pack(delivery, assortment)
        packing = delivery._qs_packing_list()
        self.assertEqual(packing["carton_count"], 3)
        colors = []
        for entry in packing["cartons"]:
            self.assertTrue(entry["complete"])
            values = self.env["product.template.attribute.value"].union(
                row["product"].product_template_attribute_value_ids for row in entry["rows"]
            )
            carton_colors = values.filtered(lambda v: v.attribute_id == self.color)
            self.assertEqual(len(carton_colors), 1, "one color per carton")
            colors.append(carton_colors.name)
        self.assertEqual(sorted(colors), ["Blue", "Red", "Red"])

    # 5. Rights

    def test_stock_manager_defines_stock_user_forms(self):
        vals = {
            "code": "R1",
            "name": "Shirts",
            "product_tmpl_id": self.shirt.id,
            "package_type_id": self.carton_type.id,
        }
        with self.assertRaises(AccessError):
            self.env["qs.stock.pack.assortment"].with_user(self.stock_user).create(vals)
        assortment = self.env["qs.stock.pack.assortment"].with_user(self.stock_manager).create(
            dict(vals, line_ids=[Command.create({"quantity": 6})])
        )
        self.assertEqual(assortment.company_id, self.company)
        as_user = assortment.with_user(self.stock_user)
        self.assertEqual(as_user.code, "R1")
        with self.assertRaises(AccessError):
            as_user.write({"name": "Other"})
        with self.assertRaises(AccessError):
            as_user.line_ids.write({"quantity": 1})
        # The stock user forms cartons with it: a line without values makes single-variant
        # cartons of 6, repeated for each size.
        delivery = self._delivery({self._variant(self.shirt, "S"): 12})
        self._pack(delivery, assortment, user=self.stock_user)
        self.assertEqual(delivery._qs_packing_list()["carton_count"], 2)

    # Lots, picked lines, later changes

    def test_lots_follow_the_reservation_across_cartons(self):
        boot = self._template("Boot", self.shoe_size, tracking="lot")
        b38, b39 = self._variant(boot, "38"), self._variant(boot, "39")
        lots = {
            name: self.env["stock.lot"].create({"name": name, "product_id": product.id})
            for name, product in (("L1", b38), ("L2", b38), ("L3", b39))
        }
        self._stock(b38, 5, lots["L1"])
        self._stock(b38, 3, lots["L2"])
        self._stock(b39, 4, lots["L3"])
        delivery = self._delivery({b38: 8, b39: 4}, in_stock=False)
        assortment = self._assortment(boot, [("38", 2), ("39", 1)], "BT3")
        self._pack(delivery, assortment)
        packing = delivery._qs_packing_list()
        self.assertEqual(
            [
                [(row["product"], row["lots"], row["quantity"]) for row in entry["rows"]]
                for entry in packing["cartons"]
            ],
            [
                [(b38, "L1", 2), (b39, "L3", 1)],
                [(b38, "L1", 2), (b39, "L3", 1)],
                [(b38, "L1, L2", 2), (b39, "L3", 1)],
                [(b38, "L2", 2), (b39, "L3", 1)],
            ],
        )
        # Each lot of a carton is its own move line, traced natively by its package.
        third = packing["cartons"][2]["carton"]
        lines = delivery.move_line_ids.filtered(
            lambda ml: ml.result_package_id == third and ml.product_id == b38
        )
        self.assertEqual(
            sorted((ml.lot_id.name, ml.quantity) for ml in lines), [("L1", 1), ("L2", 1)]
        )

    def test_only_picked_lines_once_one_is_picked(self):
        delivery = self._delivery(self._shirts(2))
        small = self._variant(self.shirt, "S") | self._variant(self.shirt, "M")
        delivery.move_line_ids.filtered(lambda ml: ml.product_id in small).picked = True
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        self._pack(delivery, assortment)
        packing = delivery._qs_packing_list()
        self.assertEqual(packing["carton_count"], 1)
        self.assertFalse(packing["cartons"][0]["complete"])
        self.assertEqual(
            self._contents(packing["cartons"][0]),
            [(self._variant(self.shirt, "S"), 2), (self._variant(self.shirt, "M"), 4)],
        )
        unpicked = delivery.move_line_ids.filtered(lambda ml: ml.product_id not in small)
        self.assertFalse(unpicked.result_package_id)

    def test_unpicked_rest_carton_kept_once_another_line_is_picked(self):
        small = self._variant(self.shirt, "S")
        shoe = self._variant(self.shoe, "40")
        delivery = self._delivery({small: 3, shoe: 2})
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        self._pack(delivery, assortment)
        rest = delivery.move_line_ids.filtered(lambda ml: ml.product_id == small)
        carton = rest.result_package_id
        self.assertTrue(carton.qs_assortment_id)
        delivery.move_line_ids.filtered(lambda ml: ml.product_id == shoe).picked = True
        self._pack(delivery, assortment)
        self.assertEqual(rest.result_package_id, carton)
        self.assertEqual(carton.qs_assortment_id, assortment)

    def test_line_in_another_unit_is_not_split(self):
        small = self._variant(self.shirt, "S")
        self._stock(small, 12)
        delivery = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        self.env["stock.move"].create(
            {
                "product_id": small.id,
                "product_uom_qty": 1,
                "uom_id": self.env.ref("uom.product_uom_dozen").id,
                "picking_id": delivery.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        delivery.action_confirm()
        delivery.action_assign()
        assortment = self._assortment(self.shirt, [("S", 1)], "SH1")
        with self.assertRaisesRegex(UserError, "product's unit"):
            self._pack(delivery, assortment)
        self.assertEqual(delivery.move_line_ids.quantity, 1)
        self.assertFalse(delivery.move_line_ids.result_package_id)

    def test_carton_changed_afterwards_is_flagged_then_formed_again(self):
        delivery = self._delivery(self._shirts(2))
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        self._pack(delivery, assortment)
        first, second = [entry["carton"] for entry in delivery._qs_packing_list()["cartons"]]
        # One XL of the second carton is no longer there.
        xl_line = delivery.move_line_ids.filtered(
            lambda ml: ml.result_package_id == second
            and ml.product_id == self._variant(self.shirt, "XL")
        )
        xl_line.quantity = 0
        packing = delivery._qs_packing_list()
        self.assertEqual([entry["complete"] for entry in packing["cartons"]], [True, False])
        self.assertIn(second.name, delivery.qs_carton_warning)
        # A new run keeps the full carton and forms the rest again in the same package.
        self._pack(delivery, assortment)
        packing = delivery._qs_packing_list()
        self.assertEqual([entry["carton"] for entry in packing["cartons"]], [first, second])
        self.assertEqual(packing["quantity"], 11)
        self.assertEqual(
            self._contents(packing["cartons"][1]),
            [(self._variant(self.shirt, size), qty) for size, qty in SHIRT_ASSORTMENT[:3]],
        )

    # Production output stored in cartons, then delivered as whole cartons

    def test_cartons_of_a_production_output_delivered_whole(self):
        # An incoming transfer stands for the output: its reservation is bypassed too.
        quantities = self._shirts(3)
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        output = self._transfer(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, quantities
        )
        self._pack(output, assortment)
        self.assertEqual(set(output.move_ids.mapped("state")), {"assigned"})
        output.button_validate()
        self.assertEqual(output.state, "done")
        cartons = self.env["stock.package"].concat(
            entry["carton"] for entry in output._qs_packing_list()["cartons"]
        )
        self.assertEqual(len(cartons), 3)
        self.assertEqual(cartons.mapped(lambda c: sum(c.quant_ids.mapped("quantity"))), [6] * 3)

        delivery = self._delivery(quantities, in_stock=False)
        self.assertEqual(delivery.move_line_ids.result_package_id, cartons)
        packing = delivery._qs_packing_list()
        self.assertEqual([entry["carton"] for entry in packing["cartons"]], list(cartons))
        self.assertTrue(all(entry["complete"] for entry in packing["cartons"]))
        # The cartons are numbered in the delivery that now packs them.
        self.assertEqual(cartons.mapped("qs_carton_picking_id"), delivery)
        self.assertEqual(cartons.mapped("qs_carton_total"), [3] * 3)
        # Putting the delivery in cartons changes nothing; once done, it still lists them.
        self._pack(delivery, assortment)
        self.assertEqual(delivery.move_line_ids.result_package_id, cartons)
        delivery.button_validate()
        self.assertEqual(delivery.state, "done")
        self.assertEqual(
            [entry["carton"] for entry in delivery._qs_packing_list()["cartons"]], list(cartons)
        )

    # One destination per carton, through the putaway strategy with the carton

    def _bin(self, name):
        return self.env["stock.location"].create(
            {"name": name, "location_id": self.stock_loc.id, "usage": "internal"}
        )

    def _with_locations(self):
        self.env.user.group_ids |= self.env.ref("stock.group_stock_multi_locations")

    def test_carton_put_away_by_its_type(self):
        self._with_locations()
        carton_bin = self._bin("Carton Bin")
        self.env["stock.putaway.rule"].create(
            {
                "location_in_id": self.stock_loc.id,
                "location_out_id": carton_bin.id,
                "package_type_ids": [Command.set(self.carton_type.ids)],
            }
        )
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        receipt = self._transfer(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, self._shirts(2)
        )
        self._pack(receipt, assortment)
        self.assertEqual(receipt.move_line_ids.location_dest_id, carton_bin)
        receipt.button_validate()
        cartons = receipt.move_line_ids.result_package_id
        self.assertEqual(len(cartons), 2)
        self.assertEqual(cartons.quant_ids.location_id, carton_bin)

    def test_mixed_carton_keeps_default_when_variant_rules_differ(self):
        self._with_locations()
        self.env["stock.putaway.rule"].create(
            {
                "location_in_id": self.stock_loc.id,
                "location_out_id": self._bin("Small Shirts").id,
                "product_id": self._variant(self.shirt, "S").id,
            }
        )
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        receipt = self._transfer(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, self._shirts(1)
        )
        self._pack(receipt, assortment)
        self.assertEqual(receipt.move_line_ids.location_dest_id, self.stock_loc)

    def test_carton_lines_get_one_destination(self):
        self._with_locations()
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        receipt = self._transfer(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, self._shirts(1)
        )
        small = receipt.move_line_ids.filtered(
            lambda ml: ml.product_id == self._variant(self.shirt, "S")
        )
        small.location_dest_id = self._bin("Small Bin")
        self._pack(receipt, assortment)
        carton = receipt.move_line_ids.result_package_id
        self.assertEqual(len(carton), 1)
        self.assertEqual(receipt.move_line_ids.location_dest_id, self.stock_loc)

    def test_unpicked_line_left_out_while_a_packed_line_is_picked(self):
        delivery = self._delivery(self._shirts(1))
        delivery.move_line_ids.picked = True
        assortment = self._assortment(self.shirt, SHIRT_ASSORTMENT, "SH6")
        self._pack(delivery, assortment)
        small = self._variant(self.shirt, "S")
        self._stock(small, 1)
        move = self.env["stock.move"].create(
            {
                "product_id": small.id,
                "product_uom_qty": 1,
                "uom_id": small.uom_id.id,
                "picking_id": delivery.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.customer_loc.id,
            }
        )
        move._action_confirm(merge=False)
        move._action_assign()
        self.assertFalse(move.move_line_ids.picked)
        self._pack(delivery, assortment)
        self.assertFalse(move.move_line_ids.result_package_id)
        self.assertEqual(delivery._qs_packing_list()["carton_count"], 1)

    # Label, packing list, export

    def test_label_packing_list_and_export(self):
        shoes = {size: self._variant(self.shoe, size) for size, _qty in SHOE_ASSORTMENT}
        quantities = {shoes[size]: qty * 2 for size, qty in SHOE_ASSORTMENT}
        quantities[shoes["40"]] += 5
        delivery = self._delivery(quantities)
        assortment = self._assortment(self.shoe, SHOE_ASSORTMENT, "SHOE12")
        self._pack(delivery, assortment)
        cartons = self.env["stock.package"].concat(
            entry["carton"] for entry in delivery._qs_packing_list()["cartons"]
        )
        self.assertEqual(len(cartons), 3)

        html = self._render("qs_stock_pack_assortment.action_report_carton_label", cartons)
        self.assertEqual(html.count("page qs_carton_label"), 3)
        for text in ("SHOE12", "Carton 1 of 3", "Carton 3 of 3", "Garment Buyer", "SO-TEST-1"):
            self.assertIn(text, html)
        self.assertIn("10.80", html)
        self.assertIn("11.40", html)
        self.assertEqual(html.count("INCOMPLETE CARTON"), 1)
        plain = self.env["stock.package"].create({"package_type_id": self.carton_type.id})
        with self.assertRaisesRegex(UserError, "Only the cartons"):
            plain._qs_carton_label_values()

        html = self._render("qs_stock_pack_assortment.action_report_carton_packing_list", delivery)
        for carton in cartons:
            self.assertIn(carton.name, html)
        self.assertEqual(html.count("qs_carton_row"), 5 * 2 + 1)
        self.assertEqual(html.count("badge text-bg-warning qs_carton_incomplete"), 1)
        self.assertIn('class="qs_carton_count">3<', html)
        self.assertIn('class="qs_piece_count">29<', html)

        # The carton list, one row per carton, is what the native export writes out.
        fields = [
            "qs_carton_number",
            "name",
            "qs_assortment_id",
            "qs_carton_content",
            "qs_carton_quantity",
            "qs_carton_net_weight",
            "qs_carton_gross_weight",
            "qs_carton_dimensions",
            "qs_carton_complete",
        ]
        rows = cartons.export_data(fields)["datas"]
        self.assertEqual([row[0] for row in rows], [1, 2, 3])
        self.assertEqual(rows[0][2], "[SHOE12] SHOE12")
        self.assertIn("%s × 2" % shoes["38"].display_name, rows[0][3])
        self.assertEqual(rows[2][3], "%s × 5" % shoes["40"].display_name)
        self.assertEqual([row[4] for row in rows], [12, 12, 5])
        self.assertAlmostEqual(rows[0][5], 10.8)
        self.assertAlmostEqual(rows[0][6], 11.4)
        self.assertEqual(rows[0][7], "600 × 400 × 300 mm")
        self.assertEqual([row[8] for row in rows], [True, True, False])

    # Lines, companies, copy

    def test_assortment_lines_are_checked(self):
        assortment = self._assortment(self.shirt, [("S", 1)], "C1")
        shirt_values = self.shirt.attribute_line_ids.product_template_value_ids
        shoe_value = self.shoe.attribute_line_ids.product_template_value_ids[:1]
        with self.assertRaisesRegex(ValidationError, "values of its product"):
            assortment.line_ids.value_ids = shoe_value
        with self.assertRaisesRegex(ValidationError, "one value per attribute"):
            assortment.line_ids.value_ids = shirt_values[:2]
        with self.assertRaisesRegex(ValidationError, "same values"):
            assortment.line_ids = [
                Command.create({"value_ids": [Command.set(shirt_values[:1].ids)], "quantity": 2})
            ]
        with self.assertRaisesRegex(ValidationError, "must be positive"):
            assortment.line_ids.quantity = 0
        tshirt = self._assortment(self.tshirt, [("S", 1)], "C2")
        red = self.tshirt.attribute_line_ids.product_template_value_ids.filtered(
            lambda v: v.name == "Red"
        )
        with self.assertRaisesRegex(ValidationError, "same attributes"):
            tshirt.line_ids = [Command.create({"value_ids": [Command.set(red.ids)]})]
        copy = assortment.copy()
        self.assertEqual(copy.code, "C1 (copy)")
        self.assertEqual(copy.line_ids.value_ids, assortment.line_ids.value_ids)

    def test_assortments_by_company(self):
        company_b = self.env["res.company"].create({"name": "Assortment Co B"})
        assortment_b = (
            self.env["qs.stock.pack.assortment"]
            .with_company(company_b)
            .create(
                {
                    "code": "B1",
                    "name": "B1",
                    "product_tmpl_id": self.shirt.id,
                    "package_type_id": self.carton_type.id,
                    "line_ids": [Command.create({"quantity": 1})],
                }
            )
        )
        self.assertEqual(assortment_b.company_id, company_b)
        found = self.env["qs.stock.pack.assortment"].with_user(self.stock_user).search([])
        self.assertNotIn(assortment_b, found)
        delivery = self._delivery({self._variant(self.shirt, "S"): 1})
        with self.assertRaisesRegex(UserError, "transfer's company"):
            delivery._qs_pack_assortment(assortment_b)
        # Nor through the package itself.
        package = self.env["stock.package"].with_user(self.stock_user).create({"name": "P-B"})
        with self.assertRaisesRegex(ValidationError, "another company"):
            package.qs_assortment_id = assortment_b
