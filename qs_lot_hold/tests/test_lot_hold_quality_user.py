# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import Form, new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestLotHoldQualityUser(BaseCommon):
    """A quality user holds Hold or Release and no inventory right: they see
    and decide on held lots and move them by the dedicated operation only."""

    # Odoo 20.0's BaseCommon runs each test as a user holding only
    # base.group_user: the scenarios run as the administrator, the rights
    # only through with_user().
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.quarantine_loc = cls.env["stock.location"].create(
            {"name": "Quarantine", "location_id": cls.warehouse.view_location_id.id}
        )
        cls.lab_loc = cls.env["stock.location"].create(
            {"name": "Laboratory", "location_id": cls.warehouse.view_location_id.id}
        )
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.product = cls.env["product.product"].create(
            {"name": "Flour", "is_storable": True, "tracking": "lot"}
        )
        cls.controller = new_test_user(
            cls.env,
            login="qs_lot_quality_controller",
            groups="base.group_user,qs_lot_hold.group_lot_hold",
        )
        cls.releaser = new_test_user(
            cls.env,
            login="qs_lot_quality_releaser",
            groups="base.group_user,qs_lot_hold.group_lot_release",
        )

    # helpers

    def _lot(self, name, quantity=0):
        lot = self.env["stock.lot"].create({"name": name, "product_id": self.product.id})
        if quantity:
            self.env["stock.quant"]._update_available_quantity(
                self.product, self.stock_loc, quantity, lot_id=lot
            )
        return lot

    def _decide(self, lot, decision_type, user):
        self.env["qs.stock.lot.hold.decide"].with_user(user).create(
            {"lot_id": lot.id, "decision_type": decision_type, "reason": "Quality check"}
        ).action_confirm()

    def _operation(self, lot, purpose, quantity, user, dest=None, **vals):
        values = {
            "lot_id": lot.id,
            "purpose": purpose,
            "quantity": quantity,
            "location_id": self.stock_loc.id,
            **vals,
        }
        if dest:
            values["location_dest_id"] = dest.id
        self.env["qs.stock.lot.hold.operation"].with_user(user).create(
            values
        ).action_confirm()

    def _quantity(self, lot, location):
        quants = self.env["stock.quant"].search(
            [("lot_id", "=", lot.id), ("location_id", "=", location.id)]
        )
        return sum(quants.mapped("quantity"))

    def _picking(self, picking_type, source, destination, quantity, lot=None):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "uom_id": self.product.uom_id.id,
                            "product_uom_qty": quantity,
                            "location_id": source.id,
                            "location_dest_id": destination.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        if lot and picking.move_ids.move_line_ids:
            picking.move_ids.move_line_ids.lot_id = lot
        elif lot:
            picking.move_ids.move_line_ids = [
                Command.create(
                    {
                        "product_id": self.product.id,
                        "uom_id": self.product.uom_id.id,
                        "lot_id": lot.id,
                        "quantity": quantity,
                        "location_id": source.id,
                        "location_dest_id": destination.id,
                    }
                )
            ]
        return picking

    # tests

    def test_quality_user_has_no_inventory_right(self):
        for user in (self.controller, self.releaser):
            with self.subTest(user=user.login):
                self.assertFalse(user.has_group("stock.group_stock_user"))
                self.assertTrue(user.has_group("qs_lot_hold.group_lot_hold"))

    def test_quality_user_cannot_validate_a_transfer(self):
        lot = self._lot("ORDINARY", 10)
        receipt_lot = self._lot("RECEIVED")
        delivery = self._picking(
            self.warehouse.out_type_id, self.stock_loc, self.customer_loc, 4
        )
        self.assertEqual(delivery.state, "assigned")
        receipt = self._picking(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, 5, receipt_lot
        )
        for user in (self.controller, self.releaser):
            for picking in (delivery, receipt):
                with self.subTest(user=user.login, picking=picking.picking_type_id.name):
                    with self.assertRaises(AccessError):
                        picking.with_user(user).button_validate()
        self.assertEqual(delivery.state, "assigned")
        self.assertNotEqual(receipt.state, "done")
        self.assertEqual(self._quantity(lot, self.stock_loc), 10)
        self.assertEqual(self._quantity(receipt_lot, self.stock_loc), 0)

    def test_quality_user_sees_and_decides_a_held_lot(self):
        lot = self._lot("SEEN", 10)
        # An open delivery reserved the lot: the hold deletes its line.
        delivery = self._picking(
            self.warehouse.out_type_id, self.stock_loc, self.customer_loc, 4
        )
        self.assertEqual(delivery.move_ids.move_line_ids.lot_id, lot)
        self._decide(lot, "block", self.controller)
        self.assertEqual(lot.qs_hold_state, "blocked")
        self.assertFalse(delivery.move_ids.move_line_ids)
        self.assertEqual(delivery.move_ids.state, "confirmed")
        # The lot form, its decisions and its stock, as the quality user.
        form = Form(lot.with_user(self.controller))
        self.assertEqual(form.qs_hold_state, "blocked")
        self.assertEqual(len(form.qs_hold_decision_ids), 1)
        as_controller = self.env["stock.quant"].with_user(self.controller)
        self.assertEqual(as_controller.search([("lot_id", "=", lot.id)]).quantity, 10)
        self.assertEqual(
            self.env["qs.stock.lot.hold.decision"].with_user(self.controller).search([]),
            lot.qs_hold_decision_ids,
        )
        with self.assertRaises(AccessError):
            self._decide(lot, "release", self.controller)
        self._decide(lot, "release", self.releaser)
        self.assertEqual(lot.qs_hold_state, "available")

    def test_quality_user_runs_each_operation_of_a_held_lot(self):
        lot = self._lot("MOVED", 20)
        self._decide(lot, "hold", self.controller)
        scrap_loc = self.company.scrap_location_id
        for purpose, quantity, user, dest in (
            ("quarantine", 6, self.controller, self.quarantine_loc),
            ("sample", 2, self.controller, self.lab_loc),
            ("destructive_analysis", 1, self.controller, self.lab_loc),
            ("supplier_return", 3, self.releaser, None),
            ("destruction", 4, self.releaser, None),
        ):
            with self.subTest(purpose=purpose):
                self._operation(lot, purpose, quantity, user, dest=dest)
        self.assertEqual(self._quantity(lot, self.quarantine_loc), 6)
        self.assertEqual(self._quantity(lot, self.lab_loc), 3)
        self.assertEqual(self._quantity(lot, self.supplier_loc), 3)
        self.assertEqual(self._quantity(lot, scrap_loc), 4)
        self.assertEqual(self._quantity(lot, self.stock_loc), 4)
        self.assertEqual(lot.qs_hold_state, "pending")
        moves = self.env["stock.move"].search([("move_line_ids.lot_id", "=", lot.id)])
        self.assertEqual(set(moves.mapped("state")), {"done"})
        self.assertEqual(set(moves.mapped("create_uid")), {self.controller, self.releaser})
        self.assertEqual(
            set(lot.message_ids.filtered(lambda m: "Laboratory" in (m.body or "")).author_id.ids),
            {self.controller.partner_id.id},
        )

    def test_inventory_user_keeps_a_restriction_on_moves(self):
        """An Inventory User who also holds Lot hold keeps their own rights: a
        restriction refusing them stock moves is not lifted by the operation."""
        store_quality = new_test_user(
            self.env,
            login="qs_lot_store_quality",
            groups="stock.group_stock_user,qs_lot_hold.group_lot_hold",
        )
        lot = self._lot("RESTRICTED", 5)
        self._decide(lot, "hold", self.controller)
        self.env["ir.access"].create(
            {
                "name": "No stock move created",
                "model_id": self.env["ir.model"]._get_id("stock.move"),
                "operation": "c",
                "domain": "[(0, '=', 1)]",
            }
        )
        self.assertFalse(self.env["stock.move"].with_user(store_quality).has_access("create"))
        with self.assertRaises(AccessError):
            self._operation(lot, "quarantine", 1, store_quality, dest=self.quarantine_loc)
        self.assertEqual(self._quantity(lot, self.stock_loc), 5)

    def test_quality_user_operation_only_on_a_held_lot_of_own_company(self):
        free = self._lot("FREE", 5)
        with self.assertRaisesRegex(AccessError, "pending or blocked lot"):
            self._operation(free, "quarantine", 1, self.controller, dest=self.quarantine_loc)
        self.assertEqual(self._quantity(free, self.stock_loc), 5)
        # The wizard's company comes from the caller: another company is refused.
        other = self.env["res.company"].create({"name": "Other Mill"})
        held = self._lot("HELD", 5)
        self._decide(held, "hold", self.controller)
        with self.assertRaises(AccessError):
            self._operation(
                held,
                "quarantine",
                1,
                self.controller,
                dest=self.quarantine_loc,
                company_id=other.id,
            )
        self.assertEqual(self._quantity(held, self.stock_loc), 5)

    def _lot_form(self, user):
        """The form view of the Lots / Serial Numbers action, as `user` loads it."""
        action = self.env.ref("stock.action_production_lot_form")
        view = action.view_ids.filtered(lambda v: v.view_mode == "form").view_id
        Lot = self.env["stock.lot"].with_user(user).with_context(display_complete=True)
        return Lot.get_views([(view.id, "form")])

    def test_quality_user_opens_the_lot_form(self):
        """CIB acceptance of 11/11: a quality user opens a lot's form and reads
        every field of it (the count buttons of sale_stock, purchase_stock or
        repair read orders they have no right on), with Hold and Release."""
        lot = self._lot("OPENED", 10)
        self._decide(lot, "block", self.controller)
        dedicated = self.env.ref(
            "qs_lot_hold.stock_lot_view_form_hold_quality", raise_if_not_found=False
        )
        for user in (self.controller, self.releaser):
            with self.subTest(user=user.login):
                views = self._lot_form(user)
                models = views["models"]
                as_user = lot.with_user(user).with_context(display_complete=True)
                names = list(models["stock.lot"]["fields"])
                values = as_user.read(names)[0]
                for name in names:
                    field = as_user._fields[name]
                    if field.type in ("one2many", "many2many") and (
                        field.comodel_name in models
                    ):
                        self.env[field.comodel_name].with_user(user).browse(
                            values[name]
                        ).read(list(models[field.comodel_name]["fields"]))
                self.assertEqual(views["views"]["form"]["id"], dedicated.id)
                arch = views["views"]["form"]["arch"]
                self.assertIn('name="qs_hold_state"', arch)
                self.assertIn('name="qs_hold_decision_ids"', arch)
        # A user with inventory rights keeps the standard lot form.
        store_quality = new_test_user(
            self.env,
            login="qs_lot_store_quality_form",
            groups="stock.group_stock_user,qs_lot_hold.group_lot_hold",
        )
        self.assertEqual(
            self._lot_form(store_quality)["views"]["form"]["id"],
            self.env.ref("stock.view_production_lot_form").id,
        )

    def test_lot_history_follows_existing_decision_read_right(self):
        lot = self._lot("HISTORY", 3)
        self._decide(lot, "hold", self.controller)
        # A test-only read grant represents a trade user who reads lots but has no
        # inventory or lot-hold right; it changes no production ACL.
        self.env["ir.access"].create(
            {
                "name": "Test trade lot reader",
                "model_id": self.env["ir.model"]._get_id("stock.lot"),
                "group_id": self.env.ref("base.group_user").id,
                "operation": "r",
                "domain": "[]",
            }
        )
        reader = new_test_user(
            self.env, login="qs_lot_trade_reader", groups="base.group_user"
        )
        Decision = self.env["qs.stock.lot.hold.decision"]
        self.assertTrue(lot.with_user(reader).has_access("read"))
        self.assertFalse(Decision.with_user(reader).has_access("read"))
        native = self._lot_form(reader)["views"]["form"]
        self.assertEqual(native["id"], self.env.ref("stock.view_production_lot_form").id)
        self.assertNotIn('name="qs_hold_decision_ids"', native["arch"])
        self.assertEqual(
            lot.with_user(reader).read(["qs_hold_state"])[0]["qs_hold_state"], "pending"
        )
        quality_view = self.env.ref("qs_lot_hold.stock_lot_view_form_hold_quality")
        self.assertNotIn(
            'name="qs_hold_decision_ids"',
            lot.with_user(reader).get_view(quality_view.id, "form")["arch"],
        )

        stock_user = new_test_user(
            self.env, login="qs_lot_stock_history", groups="stock.group_stock_user"
        )
        self.assertTrue(Decision.with_user(stock_user).has_access("read"))
        self.assertIn(
            'name="qs_hold_decision_ids"', self._lot_form(stock_user)["views"]["form"]["arch"]
        )
        self.assertEqual(len(Form(lot.with_user(stock_user)).qs_hold_decision_ids), 1)
        self.assertIn(
            'name="qs_hold_decision_ids"',
            self._lot_form(self.controller)["views"]["form"]["arch"],
        )
        self.assertEqual(len(Form(lot.with_user(self.controller)).qs_hold_decision_ids), 1)

    def test_quality_user_cannot_cancel_a_receipt(self):
        """The Cancel button of a receipt is visible to a quality user; the
        server refuses it (read only on transfers and moves)."""
        receipt = self._picking(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, 5, self._lot("KEPT")
        )
        state = receipt.state
        self.assertNotEqual(state, "cancel")
        for user in (self.controller, self.releaser):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    receipt.with_user(user).action_cancel()
        self.assertEqual(receipt.state, state)
        self.assertNotIn("cancel", receipt.move_ids.mapped("state"))
        self.assertTrue(receipt.move_ids.move_line_ids)
