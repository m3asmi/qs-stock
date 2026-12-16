# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from lxml import etree

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestLotHoldOnOperation(BaseCommon):
    # Odoo 20.0's BaseCommon runs each test as a user holding only
    # base.group_user: the scenarios run as the administrator, the rights
    # only through with_user().
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        # A machine out on a site or a rental, still in internal stock.
        cls.out_loc = cls.env["stock.location"].create(
            {"name": "Out on site", "location_id": cls.warehouse.view_location_id.id}
        )
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.in_type = cls.warehouse.in_type_id
        cls.product = cls.env["product.product"].create(
            {"name": "Machine", "is_storable": True, "tracking": "serial"}
        )
        cls.product_lot = cls.env["product.product"].create(
            {"name": "Cable", "is_storable": True, "tracking": "lot"}
        )
        cls.storekeeper = new_test_user(
            cls.env, login="qs_lot_storekeeper", groups="stock.group_stock_user"
        )
        cls.controller = new_test_user(
            cls.env, login="qs_lot_op_controller", groups="qs_lot_hold.group_lot_hold"
        )
        cls.releaser = new_test_user(
            cls.env, login="qs_lot_op_releaser", groups="qs_lot_hold.group_lot_release"
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_lot_op_manager", groups="stock.group_stock_manager"
        )

    def _lot(self, name, location=None, product=None, quantity=1):
        product = product or self.product
        lot = self.env["stock.lot"].create({"name": name, "product_id": product.id})
        if location:
            self.env["stock.quant"]._update_available_quantity(
                product, location, quantity, lot_id=lot
            )
        return lot

    def _picking(self, picking_type, source, destination, product=None):
        product = product or self.product
        picking = self.env["stock.picking"].with_company(picking_type.company_id).create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "uom_id": product.uom_id.id,
                            "product_uom_qty": 1,
                            "location_id": source.id,
                            "location_dest_id": destination.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _receive(self, lot, source, user=None):
        """Receipt of the lot, validated by the storekeeper."""
        receipt = self._picking(self.in_type, source, self.stock_loc, lot.product_id)
        receipt.move_ids.move_line_ids.write({"lot_id": lot.id, "quantity": 1})
        receipt.move_ids.picked = True
        receipt.with_user(user or self.storekeeper).button_validate()
        self.assertEqual(receipt.state, "done")
        return receipt

    def _decide(self, lot, decision_type, user):
        self.env["qs.stock.lot.hold.decide"].with_user(user).create(
            {"lot_id": lot.id, "decision_type": decision_type, "reason": "Inspection"}
        ).action_confirm()

    def test_flagged_operation_holds_done_lot(self):
        self.in_type.with_user(self.stock_manager).qs_hold_done_lots = True
        lot = self._lot("SN-BACK", self.out_loc)
        # The storekeeper has no hold right: the receipt is validated all the same,
        # the internal line leaving with the lot is done before the hold.
        receipt = self._receive(lot, self.out_loc)
        self.assertEqual(lot.qs_hold_state, "pending")
        stocked = lot.quant_ids.filtered(lambda quant: quant.quantity > 0)
        self.assertEqual(stocked.location_id, self.stock_loc)
        # The line that moved the lot is kept, done, with its lot and quantity.
        self.assertRecordValues(
            receipt.move_ids.move_line_ids,
            [{"lot_id": lot.id, "quantity": 1, "state": "done", "picked": True}],
        )
        self.assertRecordValues(
            lot.qs_hold_decision_ids,
            [
                {
                    "decision_type": "hold",
                    "state_from": "available",
                    "state_to": "pending",
                    "user_id": self.storekeeper.id,
                }
            ],
        )
        self.assertIn(receipt.name, lot.qs_hold_decision_ids.reason)
        # A later delivery does not reserve it, until a releaser releases it.
        delivery = self._picking(self.warehouse.out_type_id, self.stock_loc, self.customer_loc)
        self.assertEqual(delivery.move_ids.quantity, 0)
        self._decide(lot, "release", self.releaser)
        self.assertEqual(lot.qs_hold_state, "available")
        delivery.action_assign()
        self.assertEqual(delivery.move_ids.move_line_ids.lot_id, lot)
        delivery.move_ids.picked = True
        delivery.button_validate()
        self.assertEqual(delivery.state, "done")
        self.assertEqual(lot.qs_hold_state, "available")

    def test_hold_removes_open_line_elsewhere(self):
        self.in_type.qs_hold_done_lots = True
        lot = self._lot("LOT-BACK", self.out_loc, self.product_lot, quantity=2)
        # Another transfer reserved the other unit of the lot, still out on site.
        delivery = self._picking(
            self.warehouse.out_type_id, self.out_loc, self.customer_loc, self.product_lot
        )
        self.assertEqual(delivery.move_ids.move_line_ids.lot_id, lot)
        receipt = self._receive(lot, self.out_loc)
        self.assertEqual(lot.qs_hold_state, "pending")
        self.assertRecordValues(
            receipt.move_ids.move_line_ids,
            [{"lot_id": lot.id, "quantity": 1, "state": "done"}],
        )
        self.assertFalse(delivery.move_ids.move_line_ids)

    def test_shared_lot_line_of_other_company_kept(self):
        self.in_type.qs_hold_done_lots = True
        company_b = self.env["res.company"].create({"name": "Company B"})
        self.env.user.company_ids = [Command.link(company_b.id)]
        warehouse_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        )
        user_b = new_test_user(
            self.env,
            login="qs_lot_op_storekeeper_b",
            groups="stock.group_stock_user",
            company_id=company_b.id,
            company_ids=[Command.set(company_b.ids)],
        )
        # A lot without company: two units out on a site of A, one in the stock of B.
        lot = self._lot("LOT-SHARED", self.out_loc, self.product_lot, quantity=2)
        self.assertFalse(lot.company_id)
        self.env["stock.quant"]._update_available_quantity(
            self.product_lot, warehouse_b.lot_stock_id, 1, lot_id=lot
        )
        delivery_a = self._picking(
            self.warehouse.out_type_id, self.out_loc, self.customer_loc, self.product_lot
        )
        delivery_b = self._picking(
            warehouse_b.out_type_id,
            warehouse_b.lot_stock_id,
            self.customer_loc,
            self.product_lot,
        )
        self.assertEqual(delivery_a.move_ids.move_line_ids.lot_id, lot)
        self.assertEqual(delivery_b.move_ids.move_line_ids.lot_id, lot)
        self.assertNotIn(company_b, self.storekeeper.company_ids)
        # The storekeeper of A validates: A's open line goes, B's is left to B.
        receipt = self._receive(lot, self.out_loc)
        self.assertEqual(lot.qs_hold_state, "pending")
        self.assertRecordValues(
            receipt.move_ids.move_line_ids, [{"lot_id": lot.id, "state": "done"}]
        )
        self.assertFalse(delivery_a.move_ids.move_line_ids)
        self.assertEqual(delivery_b.move_ids.move_line_ids.lot_id, lot)
        # B cannot ship the held lot while it is pending: the guard refuses its
        # line from the moment it is picked.
        delivery_b_as_b = delivery_b.with_context(allowed_company_ids=company_b.ids).with_user(
            user_b
        )
        with self.assertRaisesRegex(UserError, "pending or blocked"):
            delivery_b_as_b.move_ids.picked = True
            delivery_b_as_b.button_validate()
        self.assertEqual(delivery_b.state, "assigned")

    def test_customer_return_keeps_other_company_line(self):
        company_b = self.env["res.company"].create({"name": "Company B"})
        self.env.user.company_ids = [Command.link(company_b.id)]
        warehouse_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        )
        # A lot without company, in the stock of B and reserved by a delivery of B.
        lot = self._lot("LOT-RETURNED", warehouse_b.lot_stock_id, self.product_lot)
        self.assertFalse(lot.company_id)
        delivery_b = self._picking(
            warehouse_b.out_type_id,
            warehouse_b.lot_stock_id,
            self.customer_loc,
            self.product_lot,
        )
        self.assertEqual(delivery_b.move_ids.move_line_ids.lot_id, lot)
        self.assertNotIn(company_b, self.storekeeper.company_ids)
        # The storekeeper of A validates a customer return of the lot: it is
        # blocked, the open line of B is left to B.
        self._receive(lot, self.customer_loc)
        self.assertEqual(lot.qs_hold_state, "blocked")
        self.assertRecordValues(
            lot.qs_hold_decision_ids,
            [{"decision_type": "block", "reason": "Customer return."}],
        )
        self.assertEqual(delivery_b.move_ids.move_line_ids.lot_id, lot)

    def test_flag_shown_without_lots_group(self):
        # product_expiry gives the lots group to every user: the form is read
        # as written, the field under no element restricted to a group.
        arch = etree.fromstring(
            self.env.ref("stock.view_picking_type_form").get_combined_arch()
        )
        field = arch.xpath("//field[@name='qs_hold_done_lots']")
        self.assertEqual(len(field), 1)
        restricted = [node.tag for node in field[0].iterancestors() if node.get("groups")]
        self.assertFalse(restricted)
        self.assertFalse(field[0].get("groups"))

    def test_done_line_added_or_relotted_later(self):
        self.in_type.qs_hold_done_lots = True
        first = self._lot("SN-FIRST")
        receipt = self._receive(first, self.supplier_loc)
        move = receipt.move_ids
        line = move.move_line_ids
        added = self._lot("SN-ADDED")
        self.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "picking_id": receipt.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "lot_id": added.id,
                "quantity": 1,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock_loc.id,
            }
        )
        relotted = self._lot("SN-RELOTTED")
        line.lot_id = relotted
        # A done line with no quantity moves nothing and holds nothing. Odoo 20.0
        # refuses to create one ("Quantity or Reserved Quantity should be set."):
        # the rule is checked on lines in memory, with a control holding its lot.
        zero, control = self._lot("SN-ZERO"), self._lot("SN-CONTROL")
        for lot, quantity in ((zero, 0), (control, 1)):
            self.env["stock.move.line"].new(
                {
                    "move_id": move.id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "lot_id": lot.id,
                    "quantity": quantity,
                }
            )._qs_hold_done_lots()
        self.assertEqual(zero.qs_hold_state, "available")
        self.assertFalse(zero.qs_hold_decision_ids)
        self.assertEqual(control.qs_hold_state, "pending")
        for lot in (added, relotted):
            with self.subTest(lot=lot.name):
                self.assertEqual(lot.qs_hold_state, "pending")
                self.assertIn(receipt.name, lot.qs_hold_decision_ids.reason)
                # The vendor location keeps a negative quant: positive ones only.
                stocked = lot.quant_ids.filtered(lambda quant: quant.quantity > 0)
                self.assertEqual(stocked.location_id, self.stock_loc)

    def test_unflagged_operation_leaves_lot(self):
        lot = self._lot("SN-FREE", self.out_loc)
        self._receive(lot, self.out_loc)
        self.assertEqual(lot.qs_hold_state, "available")
        self.assertFalse(lot.qs_hold_decision_ids)

    def test_held_lot_unchanged(self):
        self.in_type.qs_hold_done_lots = True
        pending = self._lot("SN-PENDING")
        blocked = self._lot("SN-BLOCKED")
        self._decide(pending, "hold", self.controller)
        self._decide(blocked, "block", self.controller)
        for lot, state in ((pending, "pending"), (blocked, "blocked")):
            with self.subTest(lot=lot.name):
                self._receive(lot, self.supplier_loc)
                self.assertEqual(lot.qs_hold_state, state)
                self.assertEqual(len(lot.qs_hold_decision_ids), 1)
