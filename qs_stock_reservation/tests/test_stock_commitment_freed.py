# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestStockCommitmentFreed(BaseCommon):
    """A forced validation elsewhere frees part of a commitment's reservation:
    the commitment says so instead of staying committed in silence."""

    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stock_loc = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        ).lot_stock_id
        cls.customers = cls.env.ref("stock.stock_location_customers")
        cls.product = cls.env["product.product"].create(
            {"name": "Wool", "is_storable": True, "tracking": "lot"}
        )
        cls.lot_a = cls.env["stock.lot"].create({"name": "LOT-A", "product_id": cls.product.id})
        cls.plain = cls.env["product.product"].create({"name": "Thread", "is_storable": True})
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.suppliers = cls.env.ref("stock.stock_location_suppliers")
        cls.committer = new_test_user(
            cls.env,
            login="qs_freed_committer",
            groups="qs_stock_reservation.group_stock_commitment",
        )
        cls.stock_user = new_test_user(
            cls.env, login="qs_freed_stock_user", groups="stock.group_stock_user"
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_freed_stock_manager", groups="stock.group_stock_manager"
        )
        cls.shortage = cls.env.ref("qs_stock_reservation.mail_activity_type_commitment_shortage")

    def _forced_delivery(self, quantity, product=None, lot=None):
        """Validate, as a plain inventory user, a delivery of the lot forced
        beyond what is free: Odoo frees the reservations it needs."""
        product = product or self.product
        lot = self.lot_a if lot is None else lot
        move = (
            self.env["stock.move"]
            .with_user(self.stock_user)
            .create(
                {
                    "product_id": product.id,
                    "product_uom_qty": quantity,
                    "location_id": self.stock_loc.id,
                    "location_dest_id": self.customers.id,
                    "picked": True,
                    "move_line_ids": [
                        Command.create(
                            {
                                "product_id": product.id,
                                "lot_id": lot.id,
                                "quantity": quantity,
                                "location_id": self.stock_loc.id,
                                "location_dest_id": self.customers.id,
                                "picked": True,
                            }
                        )
                    ],
                }
            )
        )
        move._action_done()
        self.assertEqual(move.state, "done")

    def _plain_commitment(self, quantity):
        commitment = (
            self.env["qs.stock.commitment"]
            .with_user(self.committer)
            .create(
                {
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.plain.id,
                                "location_id": self.stock_loc.id,
                                "quantity": quantity,
                            }
                        )
                    ],
                }
            )
        )
        commitment.action_commit()
        return commitment

    def _receipt(self, quantity, user):
        """Validate, as ``user``, a receipt of the plain product into stock:
        Odoo then reserves the waiting moves again (_trigger_assign)."""
        picking = (
            self.env["stock.picking"]
            .with_user(user)
            .create(
                {
                    "picking_type_id": self.warehouse.in_type_id.id,
                    "location_id": self.suppliers.id,
                    "location_dest_id": self.stock_loc.id,
                    "move_ids": [
                        Command.create(
                            {
                                "product_id": self.plain.id,
                                "product_uom_qty": quantity,
                                "location_id": self.suppliers.id,
                                "location_dest_id": self.stock_loc.id,
                            }
                        )
                    ],
                }
            )
        )
        picking.action_confirm()
        picking.move_ids.quantity = quantity
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def _plain_reserved(self):
        quants = self.env["stock.quant"]._gather(self.plain, self.stock_loc)
        return sum(quants.mapped("reserved_quantity"))

    def _alerts(self, commitment):
        return commitment.activity_ids.filtered(
            lambda activity: activity.activity_type_id == self.shortage
        )

    def test_forced_validation_notifies_commitment(self):
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_loc, 100, lot_id=self.lot_a
        )
        commitment = (
            self.env["qs.stock.commitment"]
            .with_user(self.committer)
            .create(
                {
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "lot_id": self.lot_a.id,
                                "location_id": self.stock_loc.id,
                                "quantity": 60,
                            }
                        )
                    ],
                }
            )
        )
        commitment.action_commit()
        line = commitment.line_ids
        self.assertEqual(line.reserved_quantity, 60)
        messages_before = commitment.message_ids

        # 80 out of 100 leave: 40 of the committed 60 are no longer covered.
        self._forced_delivery(80)

        self.assertEqual(commitment.state, "committed")
        self.assertEqual(line.reservation_id.quantity, 20)
        self.assertEqual(line.reserved_quantity, 20)
        notices = commitment.message_ids - messages_before
        self.assertTrue(
            any("Odoo freed part of the stock" in message.body for message in notices)
        )
        self.assertTrue(any("20.0" in message.body for message in notices))
        alert = self._alerts(commitment)
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.user_id, self.committer)

        # Freed again while the activity is open: a new message, no new activity.
        messages_before = commitment.message_ids
        self._forced_delivery(15)
        self.assertEqual(line.reserved_quantity, 5)
        self.assertTrue(commitment.message_ids - messages_before)
        self.assertEqual(len(self._alerts(commitment)), 1)

    def test_covered_reservation_stays_silent(self):
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_loc, 100, lot_id=self.lot_a
        )
        commitment = self.env["qs.stock.commitment"].create(
            {
                "line_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "lot_id": self.lot_a.id,
                            "location_id": self.stock_loc.id,
                            "quantity": 60,
                        }
                    )
                ],
            }
        )
        commitment.action_commit()
        messages_before = commitment.message_ids
        # 40 free: the commitment loses nothing.
        self._forced_delivery(40)
        self.assertEqual(commitment.line_ids.reserved_quantity, 60)
        self.assertFalse(self._alerts(commitment))
        self.assertFalse(
            any(
                "Odoo freed part" in message.body
                for message in commitment.message_ids - messages_before
            )
        )

    # Odoo's own re-reservation after a freeing (_trigger_assign)

    def _stock_plain(self, quantity):
        self.env["stock.quant"]._update_available_quantity(
            self.plain, self.stock_loc, quantity
        )

    def test_receipt_reserves_freed_commitment_again(self):
        self._stock_plain(10)
        commitment = self._plain_commitment(10)
        self._forced_delivery(4, self.plain, self.env["stock.lot"])
        line = commitment.line_ids
        self.assertEqual(line.reserved_quantity, 6)
        # A plain inventory user receives 10: the commitment is whole again,
        # never more than committed.
        self._receipt(10, self.stock_user)
        self.assertEqual(commitment.state, "committed")
        self.assertEqual(line.reservation_id.state, "assigned")
        self.assertEqual(line.reserved_quantity, 10)
        self.assertEqual(self._plain_reserved(), 10)

    def test_count_reserves_freed_commitment_again(self):
        self._stock_plain(10)
        commitment = self._plain_commitment(10)
        self._forced_delivery(4, self.plain, self.env["stock.lot"])
        self.assertEqual(commitment.line_ids.reserved_quantity, 6)
        quant = (
            self.env["stock.quant"]
            ._gather(self.plain, self.stock_loc)
            .with_user(self.stock_manager)
            .with_context(inventory_mode=True)
        )
        quant.write({"inventory_quantity": 20})
        quant.action_apply_inventory()
        self.assertEqual(quant.sudo().quantity, 20)
        self.assertEqual(commitment.line_ids.reserved_quantity, 10)
        self.assertEqual(self._plain_reserved(), 10)

    def test_receipt_after_commitment_fully_freed(self):
        self._stock_plain(10)
        commitment = self._plain_commitment(10)
        self._forced_delivery(10, self.plain, self.env["stock.lot"])
        line = commitment.line_ids
        self.assertEqual(line.reserved_quantity, 0)
        self.assertFalse(line.reservation_id.move_line_ids)
        # No reserved line left: Odoo creates one.
        self._receipt(5, self.stock_user)
        self.assertEqual(line.reserved_quantity, 5)
        self.assertEqual(line.reservation_id.state, "partially_available")

    def test_user_still_cannot_touch_freed_reservation(self):
        self._stock_plain(10)
        commitment = self._plain_commitment(10)
        self._forced_delivery(4, self.plain, self.env["stock.lot"])
        # Odoo's own re-reservation ran once, and left nothing open behind it.
        self._receipt(2, self.stock_user)
        line = commitment.line_ids
        self.assertEqual(line.reserved_quantity, 8)
        # Free stock that no operation reserved: only a direct action would.
        self._stock_plain(10)
        reservation = line.reservation_id.with_user(self.stock_manager)
        move = reservation.move_id
        attempts = {
            "reserve": reservation.reserve,
            # Only Odoo's re-reservation after a receipt, a count or a
            # production passes, not any assignment of the move.
            "move assign": move._action_assign,
            "release": reservation.release_reserve,
            "move cancel": move._action_cancel,
            "quantity": lambda: reservation.write({"product_uom_qty": 4}),
            "line quantity": lambda: move.move_line_ids.write({"quantity": 1}),
        }
        for label, attempt in attempts.items():
            with self.subTest(attempt=label), self.assertRaisesRegex(
                UserError, "belongs to the stock commitment"
            ):
                attempt()
        self.assertEqual(line.reserved_quantity, 8)
        self.assertEqual(self._plain_reserved(), 8)
