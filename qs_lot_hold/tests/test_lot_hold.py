# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import logging
from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon
from odoo.addons.qs_lot_hold.models.stock_lot import StockLot


@tagged("post_install", "-at_install")
class TestLotHold(BaseCommon):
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
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.product = cls.env["product.product"].create(
            {"name": "Board", "is_storable": True, "tracking": "lot"}
        )
        cls.product_release = cls.env["product.product"].create(
            {
                "name": "Resin",
                "is_storable": True,
                "tracking": "lot",
                "qs_lot_release_required": True,
            }
        )
        cls.production_loc = cls.product.property_stock_production
        cls.controller = new_test_user(
            cls.env, login="qs_lot_controller", groups="qs_lot_hold.group_lot_hold"
        )
        cls.releaser = new_test_user(
            cls.env, login="qs_lot_releaser", groups="qs_lot_hold.group_lot_release"
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_lot_stock_manager", groups="stock.group_stock_manager"
        )

    # helpers

    def _lot(self, name, product=None, **vals):
        return self.env["stock.lot"].create(
            {"name": name, "product_id": (product or self.product).id, **vals}
        )

    def _stock(self, lot, quantity, location=None):
        self.env["stock.quant"]._update_available_quantity(
            lot.product_id, location or self.stock_loc, quantity, lot_id=lot
        )

    def _quantity(self, lot, location):
        quants = self.env["stock.quant"].search(
            [("lot_id", "=", lot.id), ("location_id", "=", location.id)]
        )
        return sum(quants.mapped("quantity"))

    def _decide(self, lot, decision_type, user=None, reason="Quality check"):
        wizard = (
            self.env["qs.stock.lot.hold.decide"]
            .with_user(user or self.releaser)
            .create({"lot_id": lot.id, "decision_type": decision_type, "reason": reason})
        )
        wizard.action_confirm()

    def _operation(self, lot, purpose, quantity, user, location=None, dest=None):
        vals = {
            "lot_id": lot.id,
            "purpose": purpose,
            "quantity": quantity,
            "location_id": (location or self.stock_loc).id,
        }
        if dest:
            vals["location_dest_id"] = dest.id
        wizard = self.env["qs.stock.lot.hold.operation"].with_user(user).create(vals)
        wizard.action_confirm()

    def _delivery(self, quantity, product=None, location_dest=None):
        product = product or self.product
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": (location_dest or self.customer_loc).id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "uom_id": product.uom_id.id,
                            "product_uom_qty": quantity,
                            "location_id": self.stock_loc.id,
                            "location_dest_id": (location_dest or self.customer_loc).id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        return picking

    def _line_vals(self, move, lot, quantity):
        return {
            "move_id": move.id,
            "picking_id": move.picking_id.id,
            "product_id": move.product_id.id,
            "uom_id": move.uom_id.id,
            "lot_id": lot.id,
            "quantity": quantity,
            "location_id": move.location_id.id,
            "location_dest_id": move.location_dest_id.id,
        }

    # 1. a lot of a product that requires a release is born pending

    def test_new_lot_pending_by_any_route(self):
        receipt = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.in_type_id.id,
                "location_id": self.supplier_loc.id,
                "location_dest_id": self.stock_loc.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product_release.id,
                            "uom_id": self.product_release.uom_id.id,
                            "product_uom_qty": 10,
                            "location_id": self.supplier_loc.id,
                            "location_dest_id": self.stock_loc.id,
                        }
                    )
                ],
            }
        )
        receipt.action_confirm()
        receipt.move_ids.move_line_ids.write({"lot_name": "RECEIVED", "quantity": 10})
        receipt.move_ids.picked = True
        receipt.button_validate()
        received = receipt.move_ids.move_line_ids.lot_id
        self.assertEqual(received.name, "RECEIVED")
        entered = self._lot("ENTERED", self.product_release)
        plain = self._lot("PLAIN")
        for lot in received | entered:
            self.assertEqual(lot.qs_hold_state, "pending")
            self.assertRecordValues(
                lot.qs_hold_decision_ids,
                [{"decision_type": "hold", "state_from": "available", "state_to": "pending"}],
            )
        self.assertEqual(plain.qs_hold_state, "available")
        self.assertFalse(plain.qs_hold_decision_ids)

    # 2. reservation leaves a held lot out

    def test_reservation_skips_held_lot(self):
        held = self._lot("HELD")
        free = self._lot("FREE")
        self._stock(held, 10)
        self._stock(free, 5)
        self._decide(held, "hold", self.controller)
        quant = self.env["stock.quant"].search([("lot_id", "=", held.id)])
        self.assertEqual(quant.available_quantity, 0)
        delivery = self._delivery(12)
        delivery.action_assign()
        self.assertEqual(delivery.move_ids.quantity, 5)
        self.assertEqual(delivery.move_ids.move_line_ids.lot_id, free)

    # 3. a blocked lot chosen by hand is refused, even forced

    def test_blocked_lot_refused_by_hand(self):
        blocked = self._lot("BLOCKED")
        free = self._lot("FREE")
        self._stock(blocked, 10)
        self._stock(free, 10)
        self._decide(blocked, "block", self.controller)
        delivery = self._delivery(3)
        move = delivery.move_ids
        with self.assertRaises(UserError):
            self.env["stock.move.line"].create(self._line_vals(move, blocked, 3))
        line = self.env["stock.move.line"].create(self._line_vals(move, free, 3))
        with self.assertRaises(UserError):
            line.lot_id = blocked
        # A component issued to production: same refusal.
        component = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 2,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.production_loc.id,
            }
        )
        component._action_confirm()
        with self.assertRaises(UserError):
            self.env["stock.move.line"].create(self._line_vals(component, blocked, 2))
        # Forced: a line reserved and picked before a block that skipped its
        # deletion (direct state write) is refused when written, and at validation.
        move.picked = True
        free.sudo().write({"qs_hold_state": "blocked"})
        with self.assertRaises(UserError):
            line.quantity = 2
        with self.assertRaises(UserError):
            delivery.button_validate()
        self.assertEqual(delivery.state, "assigned")
        # Done lines update the quants at once: a move created done, or a done
        # line whose quantity or lot changes, cannot take a held lot out.
        with self.assertRaises(UserError):
            self.env["stock.move"].create(
                {
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "product_uom_qty": 2,
                    "location_id": self.stock_loc.id,
                    "location_dest_id": self.customer_loc.id,
                    "state": "done",
                    "move_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "uom_id": self.product.uom_id.id,
                                "lot_id": blocked.id,
                                "quantity": 2,
                                "location_id": self.stock_loc.id,
                                "location_dest_id": self.customer_loc.id,
                            }
                        )
                    ],
                }
            )
        # is_inventory is a plain field: a hand-made "inventory" move is refused,
        # only Odoo's own inventory count (test 5) takes a held lot out.
        fake_count = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 2,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.product.property_stock_inventory.id,
                "is_inventory": True,
            }
        )
        fake_count._action_confirm()
        with self.assertRaises(UserError):
            self.env["stock.move.line"].create(self._line_vals(fake_count, blocked, 2))
        shipped = self._lot("SHIPPED")
        self._stock(shipped, 5)
        shipment = self._delivery(2)
        shipment.action_assign()
        shipment.move_ids.picked = True
        shipment.button_validate()
        done_line = shipment.move_ids.move_line_ids
        self.assertEqual((done_line.lot_id, done_line.state), (shipped, "done"))
        with self.assertRaises(UserError):
            done_line.lot_id = blocked
        self._decide(shipped, "block", self.controller)
        with self.assertRaises(UserError):
            done_line.quantity = 3
        self.assertEqual(self._quantity(blocked, self.stock_loc), 10)
        self.assertEqual(self._quantity(shipped, self.stock_loc), 3)

    # 4. holding a reserved and picked lot deletes its line

    def test_block_deletes_reserved_picked_line(self):
        lot = self._lot("LOT")
        self._stock(lot, 10)
        delivery = self._delivery(4)
        delivery.action_assign()
        delivery.move_ids.picked = True
        self.assertEqual(delivery.move_ids.move_line_ids.lot_id, lot)
        self._decide(lot, "block", self.controller)
        self.assertFalse(delivery.move_ids.move_line_ids)
        quant = self.env["stock.quant"].search([("lot_id", "=", lot.id)])
        self.assertEqual(quant.reserved_quantity, 0)
        delivery.action_assign()
        self.assertFalse(delivery.move_ids.move_line_ids)
        with self.assertRaises(UserError):
            self.env["stock.move.line"].create(self._line_vals(delivery.move_ids, lot, 4))

    # 5. the dedicated operation, and nothing else, moves a held lot

    def test_dedicated_operation(self):
        lot = self._lot("RESIN", self.product_release)
        self._stock(lot, 20)
        lab_loc = self.env["stock.location"].create(
            {"name": "Lab", "location_id": self.warehouse.view_location_id.id}
        )
        # A push rule chains a move to the quarantine: the exemption covers the
        # dedicated move only, the chained move does not get the held lot.
        route = self.env["stock.route"].create(
            {
                "name": "Quarantine to lab",
                "product_selectable": True,
                "rule_ids": [
                    Command.create(
                        {
                            "name": "Quarantine to lab",
                            "action": "push",
                            "auto": "manual",
                            "location_src_id": self.quarantine_loc.id,
                            "location_dest_id": lab_loc.id,
                            "picking_type_id": self.warehouse.int_type_id.id,
                        }
                    )
                ],
            }
        )
        self.product_release.route_ids = route
        self._operation(lot, "quarantine", 10, self.controller, dest=self.quarantine_loc)
        chained = self.env["stock.move"].search(
            [
                ("product_id", "=", self.product_release.id),
                ("location_id", "=", self.quarantine_loc.id),
            ]
        )
        self.assertEqual(len(chained), 1)
        chained._action_assign()
        self.assertFalse(chained.move_line_ids)
        with self.assertRaises(UserError):
            self.env["stock.move.line"].create(self._line_vals(chained, lot, 10))
        self._operation(lot, "sample", 2, self.controller, dest=lab_loc)
        self.assertEqual(self._quantity(lot, self.quarantine_loc), 10)
        self.assertEqual(self._quantity(lot, lab_loc), 2)
        quant = self.env["stock.quant"].search(
            [("lot_id", "=", lot.id), ("location_id", "=", self.quarantine_loc.id)]
        )
        quant.inventory_quantity = 9
        quant.action_apply_inventory()
        self.assertEqual(quant.quantity, 9)
        # Out of internal stock, whatever the purpose: the release right only.
        scrap_loc = self.company.scrap_location_id
        for purpose, dest in (
            ("sample", self.customer_loc),
            ("destructive_analysis", scrap_loc),
            ("sample", self.supplier_loc),
            ("supplier_return", None),
            ("destruction", None),
        ):
            with self.subTest(purpose=purpose, dest=dest and dest.name):
                with self.assertRaises(AccessError):
                    self._operation(lot, purpose, 1, self.controller, dest=dest)
                self._operation(lot, purpose, 1, self.releaser, dest=dest)
        self.assertEqual(self._quantity(lot, self.stock_loc), 3)
        self.assertEqual(lot.qs_hold_state, "pending")
        transfer = self.env["stock.move"].create(
            {
                "product_id": self.product_release.id,
                "uom_id": self.product_release.uom_id.id,
                "product_uom_qty": 1,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.quarantine_loc.id,
            }
        )
        transfer._action_confirm()
        for context in ({}, {"qs_lot_hold.operation": True, "qs_lot_hold_operation": True}):
            with self.subTest(context=context), self.assertRaises(UserError):
                self.env["stock.move.line"].with_context(**context).create(
                    self._line_vals(transfer, lot, 1)
                )

    # 6. a customer return blocks its whole lot

    def test_customer_return_blocks_lot(self):
        lot = self._lot("RETURNED")
        self._stock(lot, 5)
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 20,
                "location_id": self.customer_loc.id,
                "location_dest_id": self.stock_loc.id,
                "picked": True,
                "move_line_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "uom_id": self.product.uom_id.id,
                            "lot_id": lot.id,
                            "quantity": 20,
                            "location_id": self.customer_loc.id,
                            "location_dest_id": self.stock_loc.id,
                        }
                    )
                ],
            }
        )
        move._action_done()
        self.assertEqual(lot.qs_hold_state, "blocked")
        self.assertRecordValues(
            lot.qs_hold_decision_ids,
            [
                {
                    "decision_type": "block",
                    "state_from": "available",
                    "state_to": "blocked",
                    "reason": "Customer return.",
                }
            ],
        )
        self.assertEqual(lot.product_qty, 25)

    # 7. rights on decisions, the state and the decision records

    def test_rights_and_immutability(self):
        lot = self._lot("LOT")
        self._decide(lot, "block", self.controller)
        self.assertEqual(lot.qs_hold_state, "blocked")
        with self.assertRaises(AccessError):
            self._decide(lot, "release", self.controller)
        with self.assertRaises(UserError):
            self._decide(lot, "release", self.releaser, reason="  ")
        self._decide(lot, "derogation", self.releaser)
        self.assertEqual(lot.qs_hold_state, "available")
        lots = self.env["stock.lot"].with_user(self.stock_manager)
        with self.assertRaises(AccessError):
            lot.with_user(self.stock_manager).write({"qs_hold_state": "blocked"})
        with self.assertRaises(AccessError):
            lots.create(
                {"name": "FORCED", "product_id": self.product.id, "qs_hold_state": "blocked"}
            )
        with self.assertRaises(AccessError):
            lots.with_context(default_qs_hold_state="blocked").create(
                {"name": "DEFAULT", "product_id": self.product.id}
            )
        decision = lot.qs_hold_decision_ids[0]
        self.assertEqual(len(lot.qs_hold_decision_ids), 2)
        for user in (self.releaser, self.stock_manager):
            with self.subTest(user=user.login):
                decisions = decision.with_user(user)
                with self.assertRaises(AccessError):
                    decisions.write({"reason": "Changed"})
                with self.assertRaises(AccessError):
                    decisions.unlink()
                with self.assertRaises(AccessError):
                    decisions.create(
                        {
                            "lot_id": lot.id,
                            "state_from": "available",
                            "state_to": "blocked",
                            "decision_type": "block",
                            "reason": "By hand",
                            "user_id": user.id,
                        }
                    )
        self.assertEqual(decision.reason, "Quality check")

    # 8. the daily cron blocks a lot past its removal date, once

    def test_cron_blocks_expired_lot_once(self):
        product = self.env["product.product"].create(
            {
                "name": "Glue",
                "is_storable": True,
                "tracking": "lot",
                "use_expiration_date": True,
            }
        )
        now = fields.Datetime.now()
        expired = self._lot("EXPIRED", product, removal_date=now - timedelta(days=1))
        fresh = self._lot("FRESH", product, removal_date=now + timedelta(days=30))
        self._stock(expired, 5)
        self._stock(fresh, 5)
        cron = self.env.ref("qs_lot_hold.ir_cron_lot_block_expired")
        for _run in range(2):
            # The cron runs on a new cursor: share the test transaction.
            with self.registry_test_mode():
                cron.method_direct_trigger()
        expired.invalidate_recordset()
        fresh.invalidate_recordset()
        self.assertEqual(expired.qs_hold_state, "blocked")
        self.assertRecordValues(
            expired.qs_hold_decision_ids, [{"decision_type": "block", "state_to": "blocked"}]
        )
        self.assertEqual(fresh.qs_hold_state, "available")
        self.assertFalse(fresh.qs_hold_decision_ids)

    def test_cron_skips_refused_lot(self):
        """A lot whose block another module refuses is skipped and logged; the
        other expired lots are still blocked in the same run."""
        product = self.env["product.product"].create(
            {
                "name": "Varnish",
                "is_storable": True,
                "tracking": "lot",
                "use_expiration_date": True,
            }
        )
        past = fields.Datetime.now() - timedelta(days=1)
        refused = self._lot("REFUSED", product, removal_date=past)
        expired = self._lot("EXPIRED-TOO", product, removal_date=past)
        self._stock(refused, 5)
        self._stock(expired, 5)
        original = StockLot._qs_apply_decision

        def refusing(lots, decision_type, reason, own_companies=False):
            # Stands for another module's guard refusing this lot's block.
            if refused in lots:
                raise UserError("Refused by another module")
            return original(lots, decision_type, reason, own_companies)

        with (
            patch.object(StockLot, "_qs_apply_decision", refusing),
            self.assertLogs("odoo.addons.qs_lot_hold.models.stock_lot", logging.WARNING) as logs,
        ):
            self.env["stock.lot"]._cron_qs_block_expired()
        self.assertIn("REFUSED", "\n".join(logs.output))
        self.assertEqual(refused.qs_hold_state, "available")
        self.assertFalse(refused.qs_hold_decision_ids)
        self.assertEqual(expired.qs_hold_state, "blocked")

    # 9. company rule on decisions

    def test_decision_company_rule(self):
        other = self.env["res.company"].create({"name": "Other company"})
        other_product = self.env["product.product"].create(
            {
                "name": "Other board",
                "is_storable": True,
                "tracking": "lot",
                "company_id": other.id,
            }
        )
        own_lot = self._lot("OWN")
        other_lot = self._lot("OTHER", other_product)
        self.assertEqual(other_lot.company_id, other)
        (own_lot | other_lot).sudo()._qs_decide("hold", "Audit")
        decisions = self.env["qs.stock.lot.hold.decision"].with_user(self.controller)
        self.assertEqual(decisions.search([]).lot_id, own_lot)
        other_decision = other_lot.qs_hold_decision_ids
        with self.assertRaises(AccessError):
            other_decision.with_user(self.controller).read(["reason"])
        # A lot shared by all companies: the decision takes the deciding
        # company, and keeps it when the lot later changes company.
        own_decision = own_lot.qs_hold_decision_ids
        self.assertFalse(own_lot.company_id)
        self.assertEqual(own_decision.company_id, self.company)
        own_lot.company_id = other
        self.assertEqual(own_decision.company_id, self.company)
        self.assertEqual(decisions.search([]), own_decision)
        with self.assertRaises(AccessError):
            own_decision.with_user(self.releaser).write({"company_id": other.id})

    # 10. a done line whose locations change cannot take a held lot out

    def _done_line(self, lot, source, destination, quantity):
        move = self.env["stock.move"].create(
            {
                "product_id": lot.product_id.id,
                "uom_id": lot.product_id.uom_id.id,
                "product_uom_qty": quantity,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "picked": True,
                "move_line_ids": [
                    Command.create(
                        {
                            "product_id": lot.product_id.id,
                            "uom_id": lot.product_id.uom_id.id,
                            "lot_id": lot.id,
                            "quantity": quantity,
                            "location_id": source.id,
                            "location_dest_id": destination.id,
                        }
                    )
                ],
            }
        )
        move._action_done()
        self.assertEqual(move.move_line_ids.state, "done")
        return move.move_line_ids

    def test_done_line_destination_changed(self):
        # Odoo undoes a done line at its old destination, then redoes it at the
        # new one: the old destination loses the lot.
        received = self._lot("RECEIVED-HELD")
        receipt_line = self._done_line(received, self.supplier_loc, self.stock_loc, 5)
        self._decide(received, "hold", self.controller)
        returned = self._lot("RETURNED-BLOCKED")
        return_line = self._done_line(returned, self.customer_loc, self.stock_loc, 3)
        self.assertEqual(returned.qs_hold_state, "blocked")
        for line, dest in (
            (receipt_line, self.customer_loc),
            (receipt_line, self.quarantine_loc),
            (return_line, self.customer_loc),
        ):
            with self.subTest(lot=line.lot_id.name, dest=dest.name):
                with self.assertRaisesRegex(UserError, "pending or blocked"):
                    line.location_dest_id = dest
        self.assertEqual(self._quantity(received, self.stock_loc), 5)
        self.assertEqual(self._quantity(returned, self.stock_loc), 3)
        # The new destination is refused before Odoo moves any quant: a caller
        # catching the refusal, without a savepoint, finds nothing changed.
        shipped = self._lot("DROPSHIPPED-HELD")
        dropship_line = self._done_line(shipped, self.supplier_loc, self.customer_loc, 2)
        self._decide(shipped, "hold", self.controller)
        try:
            dropship_line.location_dest_id = self.stock_loc
        except UserError as error:
            self.assertIn("pending or blocked", str(error))
        else:
            self.fail("A held lot was brought into stock by a done line.")
        self.assertEqual(self._quantity(shipped, self.stock_loc), 0)
        self.assertEqual(self._quantity(shipped, self.customer_loc), 2)
        # So is a new source: the line would take the held lot out of stock.
        try:
            dropship_line.location_id = self.stock_loc
        except UserError as error:
            self.assertIn("pending or blocked", str(error))
        else:
            self.fail("A held lot was taken out of stock by a done line.")
        self.assertEqual(self._quantity(shipped, self.stock_loc), 0)
        self.assertEqual(self._quantity(shipped, self.customer_loc), 2)
        # The lot written with the locations is checked as well.
        other = self._lot("RECEIVED-OTHER")
        other_line = self._done_line(other, self.supplier_loc, self.stock_loc, 1)
        with self.assertRaisesRegex(UserError, "pending or blocked"):
            other_line.write(
                {"lot_id": received.id, "location_dest_id": self.customer_loc.id}
            )
        self.assertEqual(self._quantity(other, self.stock_loc), 1)
        # And the lot of a quant written on the line, before any quant moves.
        held_quant = self.env["stock.quant"].search(
            [("lot_id", "=", received.id), ("location_id", "=", self.stock_loc.id)]
        )
        try:
            other_line.write(
                {"quant_id": held_quant.id, "location_dest_id": self.customer_loc.id}
            )
        except UserError as error:
            self.assertIn("pending or blocked", str(error))
        else:
            self.fail("A held lot was taken out of stock through its quant.")
        self.assertEqual(self._quantity(other, self.stock_loc), 1)
        self.assertEqual(self._quantity(received, self.stock_loc), 5)
        # An available lot: the change goes through and moves the quants.
        free = self._lot("RECEIVED-FREE")
        free_line = self._done_line(free, self.supplier_loc, self.stock_loc, 4)
        free_line.location_dest_id = self.quarantine_loc
        self.assertEqual(self._quantity(free, self.stock_loc), 0)
        self.assertEqual(self._quantity(free, self.quarantine_loc), 4)

    # 11. a personal default never gives a lot a hold state

    def test_personal_default_hold_state(self):
        self.env["ir.default"].with_user(self.stock_manager).set(
            "stock.lot", "qs_hold_state", "blocked", user_id=True
        )
        lots = self.env["stock.lot"].with_user(self.stock_manager)
        lot = lots.create({"name": "DEFAULTED", "product_id": self.product.id})
        self.assertEqual(lot.qs_hold_state, "available")
        self.assertFalse(lot.qs_hold_decision_ids)
        # A product that requires a release: pending, through its decision.
        held = lots.create({"name": "DEFAULTED-HELD", "product_id": self.product_release.id})
        self.assertEqual(held.qs_hold_state, "pending")
        self.assertRecordValues(
            held.qs_hold_decision_ids,
            [{"decision_type": "hold", "state_from": "available", "state_to": "pending"}],
        )

    # 12. a decision that does not fit the lot's hold state is refused

    def test_decision_refused_out_of_its_states(self):
        lot = self._lot("FREE")
        with self.assertRaisesRegex(UserError, "does not apply to the current hold state"):
            self._decide(lot, "release", self.releaser)
        self.assertEqual(lot.qs_hold_state, "available")
        self.assertFalse(lot.qs_hold_decision_ids)
        self._decide(lot, "block", self.controller)
        for decision_type in ("hold", "block"):
            with self.subTest(decision_type=decision_type):
                with self.assertRaisesRegex(
                    UserError, "does not apply to the current hold state"
                ):
                    self._decide(lot, decision_type, self.controller)
                self.assertEqual(lot.qs_hold_state, "blocked")
                self.assertEqual(len(lot.qs_hold_decision_ids), 1)

    # 13. the dedicated operation refuses what does not fit, and moves nothing

    def _assert_nothing_moved(self, lot, moves_before):
        moves = self.env["stock.move"].search_count([("product_id", "=", self.product.id)])
        self.assertEqual(moves, moves_before)
        self.assertEqual(self._quantity(lot, self.stock_loc), 10)
        self.assertEqual(self._quantity(lot, self.quarantine_loc), 0)

    def test_operation_refusals(self):
        lot = self._lot("REFUSED")
        self._stock(lot, 10)
        moves_before = self.env["stock.move"].search_count(
            [("product_id", "=", self.product.id)]
        )
        # A user outside the lot hold group, on a wizard made for them.
        wizard = (
            self.env["qs.stock.lot.hold.operation"]
            .sudo()
            .create(
                {
                    "lot_id": lot.id,
                    "purpose": "quarantine",
                    "quantity": 1,
                    "location_id": self.stock_loc.id,
                    "location_dest_id": self.quarantine_loc.id,
                }
            )
        )
        with self.assertRaisesRegex(AccessError, "not allowed to run a lot hold operation"):
            wizard.with_user(self.stock_manager).action_confirm()
        self._assert_nothing_moved(lot, moves_before)
        # A source location that is not internal.
        with self.assertRaisesRegex(UserError, "starts from an internal location"):
            self._operation(
                lot,
                "quarantine",
                1,
                self.controller,
                location=self.supplier_loc,
                dest=self.quarantine_loc,
            )
        self._assert_nothing_moved(lot, moves_before)
        # A destination that does not fit: a view, the wrong type for the
        # purpose, the source itself.
        for purpose, dest, user in (
            ("sample", self.warehouse.view_location_id, self.releaser),
            ("quarantine", self.customer_loc, self.releaser),
            ("destruction", self.quarantine_loc, self.controller),
            ("quarantine", self.stock_loc, self.controller),
        ):
            with self.subTest(purpose=purpose, dest=dest.name):
                with self.assertRaisesRegex(UserError, "is not a valid destination"):
                    self._operation(lot, purpose, 1, user, dest=dest)
                self._assert_nothing_moved(lot, moves_before)
        # A quantity that is not positive.
        for quantity in (0, -1):
            with self.subTest(quantity=quantity):
                with self.assertRaisesRegex(UserError, "must be positive"):
                    self._operation(
                        lot, "quarantine", quantity, self.controller, dest=self.quarantine_loc
                    )
                self._assert_nothing_moved(lot, moves_before)
        # More than the lot has in the source location.
        with self.assertRaisesRegex(UserError, "are available in"):
            self._operation(lot, "quarantine", 11, self.controller, dest=self.quarantine_loc)
        self._assert_nothing_moved(lot, moves_before)
