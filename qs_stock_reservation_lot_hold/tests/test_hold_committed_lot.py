# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import logging
from datetime import timedelta

from odoo import Command, fields
from odoo.tests import new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestHoldCommittedLot(BaseCommon):
    """A lot reserved by a stock commitment can still be held, blocked or
    recalled: the commitment's reservation of the lot is freed and the
    commitment says so. The removal-date cron leaves such a lot alone."""

    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stock_loc = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        ).lot_stock_id
        cls.product = cls.env["product.product"].create(
            {
                "name": "Glue",
                "is_storable": True,
                "tracking": "lot",
                "use_expiration_date": True,
            }
        )
        cls.committer = new_test_user(
            cls.env,
            login="qs_hold_committer",
            groups="qs_stock_reservation.group_stock_commitment",
        )
        cls.controller = new_test_user(
            cls.env, login="qs_hold_controller", groups="qs_lot_hold.group_lot_hold"
        )
        cls.shortage = cls.env.ref(
            "qs_stock_reservation.mail_activity_type_commitment_shortage"
        )

    def _stocked_lot(self, name, removal_date=None):
        lot = self.env["stock.lot"].create(
            {
                "name": name,
                "product_id": self.product.id,
                "removal_date": removal_date or fields.Datetime.now() + timedelta(days=30),
            }
        )
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_loc, 10, lot_id=lot
        )
        return lot

    def _commitment(self, lot, quantity=4):
        commitment = (
            self.env["qs.stock.commitment"]
            .with_user(self.committer)
            .create(
                {
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "lot_id": lot.id,
                                "location_id": self.stock_loc.id,
                                "quantity": quantity,
                            }
                        )
                    ],
                }
            )
        )
        commitment.action_commit()
        self.assertEqual(commitment.line_ids.reserved_quantity, quantity)
        return commitment

    def _decide(self, lot, decision_type, reason="Supplier recall"):
        wizard = (
            self.env["qs.stock.lot.hold.decide"]
            .with_user(self.controller)
            .create({"lot_id": lot.id, "decision_type": decision_type, "reason": reason})
        )
        wizard.action_confirm()

    def _assert_freed_and_recorded(self, commitment, lot, reason):
        commitment.invalidate_recordset()
        commitment.line_ids.invalidate_recordset()
        self.assertEqual(commitment.state, "committed")
        self.assertEqual(commitment.line_ids.reserved_quantity, 0)
        reserved = self.env["stock.move.line"].search(
            [("lot_id", "=", lot.id), ("state", "not in", ("done", "cancel"))]
        )
        self.assertFalse(reserved)
        bodies = " ".join(commitment.message_ids.mapped("body"))
        self.assertIn(reason, bodies)
        self.assertIn(lot.name, bodies)
        self.assertTrue(
            commitment.activity_ids.filtered(lambda a: a.activity_type_id == self.shortage)
        )

    def test_hold_committed_lot_frees_commitment(self):
        lot = self._stocked_lot("LOT-HOLD")
        commitment = self._commitment(lot)
        self._decide(lot, "hold")
        self.assertEqual(lot.qs_hold_state, "pending")
        self._assert_freed_and_recorded(commitment, lot, "Supplier recall")
        # The author still releases the commitment by its own path.
        commitment.with_user(self.committer).action_release()
        self.assertEqual(commitment.state, "released")

    def test_block_committed_lot_frees_commitment(self):
        lot = self._stocked_lot("LOT-BLOCK")
        commitment = self._commitment(lot)
        self._decide(lot, "block", reason="Contamination")
        self.assertEqual(lot.qs_hold_state, "blocked")
        self._assert_freed_and_recorded(commitment, lot, "Contamination")

    def test_hold_of_another_lot_leaves_commitment_alone(self):
        lot = self._stocked_lot("LOT-OTHER")
        commitment = self._commitment(lot)
        free_lot = self._stocked_lot("LOT-FREE")
        self._decide(free_lot, "hold")
        commitment.invalidate_recordset()
        self.assertEqual(commitment.line_ids.reserved_quantity, 4)
        self.assertFalse(commitment.activity_ids)

    def test_customer_return_blocks_committed_lot(self):
        """An automatic block (customer return) frees the commitment too."""
        lot = self._stocked_lot("LOT-RETURN")
        commitment = self._commitment(lot)
        stock_user = new_test_user(
            self.env, login="qs_hold_stock_user", groups="stock.group_stock_user"
        )
        self._customer_return(lot, stock_user)
        self.assertEqual(lot.qs_hold_state, "blocked")
        self._assert_freed_and_recorded(commitment, lot, "Customer return.")

    def test_return_in_another_company_leaves_commitment_alone(self):
        """A customer return in company A blocks a lot shared with company B
        but deletes A's lines only: B's commitment keeps its reservation and
        records nothing."""
        company_a = self.env.company
        company_b = self.env["res.company"].create({"name": "QS Hold Company B"})
        stock_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        ).lot_stock_id
        lot = self.env["stock.lot"].create(
            {
                "name": "LOT-SHARED",
                "product_id": self.product.id,
                "company_id": False,
                "removal_date": fields.Datetime.now() + timedelta(days=30),
            }
        )
        self.env["stock.quant"]._update_available_quantity(
            self.product, stock_b, 10, lot_id=lot
        )
        committer_b = new_test_user(
            self.env,
            login="qs_hold_committer_b",
            groups="qs_stock_reservation.group_stock_commitment",
            company_id=company_b.id,
            company_ids=[Command.set([company_a.id, company_b.id])],
        )
        commitment = (
            self.env["qs.stock.commitment"]
            .with_user(committer_b)
            .with_company(company_b)
            .create(
                {
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "lot_id": lot.id,
                                "location_id": stock_b.id,
                                "quantity": 4,
                            }
                        )
                    ],
                }
            )
        )
        commitment.action_commit()
        self.assertEqual(commitment.company_id, company_b)
        # A count in B leaves 2: Odoo frees part of B's commitment, now short.
        quant = self.env["stock.quant"].search(
            [("lot_id", "=", lot.id), ("location_id", "=", stock_b.id)]
        ).with_company(company_b)
        quant.inventory_quantity = 2
        quant.action_apply_inventory()
        commitment.line_ids.invalidate_recordset()
        self.assertEqual(commitment.line_ids.reserved_quantity, 2)
        stock_user_a = new_test_user(
            self.env, login="qs_hold_stock_user_a", groups="stock.group_stock_user"
        )
        self._customer_return(lot, stock_user_a)
        self.assertEqual(lot.qs_hold_state, "blocked")
        commitment.invalidate_recordset()
        commitment.line_ids.invalidate_recordset()
        # Not freed by A's return, and not told it was.
        self.assertEqual(commitment.line_ids.reserved_quantity, 2)
        self.assertNotIn(
            "Customer return.", " ".join(commitment.message_ids.mapped("body"))
        )

    def _customer_return(self, lot, user):
        """Validate, as ``user``, a return of one unit of the lot from a
        customer into the stock of the current company: qs_lot_hold blocks it
        for the user's companies."""
        customers = self.env.ref("stock.stock_location_customers")
        move = (
            self.env["stock.move"]
            .with_user(user)
            .create(
                {
                    "product_id": self.product.id,
                    "product_uom_qty": 1,
                    "location_id": customers.id,
                    "location_dest_id": self.stock_loc.id,
                    "picked": True,
                    "move_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "lot_id": lot.id,
                                "quantity": 1,
                                "location_id": customers.id,
                                "location_dest_id": self.stock_loc.id,
                                "picked": True,
                            }
                        )
                    ],
                }
            )
        )
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_cron_skips_committed_lot(self):
        committed_lot = self._stocked_lot("LOT-COMMITTED")
        commitment = self._commitment(committed_lot)
        past = fields.Datetime.now() - timedelta(days=1)
        committed_lot.removal_date = past
        expired_lot = self._stocked_lot("LOT-EXPIRED", removal_date=past)
        cron = self.env.ref("qs_lot_hold.ir_cron_lot_block_expired")
        logger = "odoo.addons.qs_stock_reservation_lot_hold.models.stock_lot"
        with self.assertLogs(logger, logging.WARNING) as logs:
            # The cron runs on a new cursor: share the test transaction.
            with self.registry_test_mode():
                cron.method_direct_trigger()
        self.assertIn("LOT-COMMITTED", "\n".join(logs.output))
        committed_lot.invalidate_recordset()
        expired_lot.invalidate_recordset()
        self.assertEqual(expired_lot.qs_hold_state, "blocked")
        self.assertEqual(committed_lot.qs_hold_state, "available")
        self.assertFalse(committed_lot.qs_hold_decision_ids)
        commitment.invalidate_recordset()
        self.assertEqual(commitment.line_ids.reserved_quantity, 4)
