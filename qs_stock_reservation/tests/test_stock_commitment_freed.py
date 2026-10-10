# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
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
        cls.committer = new_test_user(
            cls.env,
            login="qs_freed_committer",
            groups="qs_stock_reservation.group_stock_commitment",
        )
        cls.stock_user = new_test_user(
            cls.env, login="qs_freed_stock_user", groups="stock.group_stock_user"
        )
        cls.shortage = cls.env.ref("qs_stock_reservation.mail_activity_type_commitment_shortage")

    def _forced_delivery(self, quantity):
        """Validate, as a plain inventory user, a delivery of the lot forced
        beyond what is free: Odoo frees the reservations it needs."""
        move = (
            self.env["stock.move"]
            .with_user(self.stock_user)
            .create(
                {
                    "product_id": self.product.id,
                    "product_uom_qty": quantity,
                    "location_id": self.stock_loc.id,
                    "location_dest_id": self.customers.id,
                    "picked": True,
                    "move_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "lot_id": self.lot_a.id,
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
