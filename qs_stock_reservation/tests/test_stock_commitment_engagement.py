# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from datetime import timedelta

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import Form, new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestStockCommitmentEngagement(BaseCommon):
    """Committing reserves the stock, releasing frees it, the alert never
    releases, and the availability view splits what is reserved (trial T6)."""

    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.stock_loc = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        ).lot_stock_id
        cls.customers = cls.env.ref("stock.stock_location_customers")
        kg = cls.env.ref("uom.product_uom_kgm")
        cls.product = cls.env["product.product"].create(
            {"name": "Wool", "is_storable": True, "tracking": "lot", "uom_id": kg.id}
        )
        cls.plain = cls.env["product.product"].create(
            {"name": "Thread", "is_storable": True, "uom_id": kg.id}
        )
        cls.lot_a, cls.lot_b = cls.env["stock.lot"].create(
            [
                {"name": "LOT-A", "product_id": cls.product.id},
                {"name": "LOT-B", "product_id": cls.product.id},
            ]
        )
        cls.committer = new_test_user(
            cls.env,
            login="qs_eng_committer",
            groups="qs_stock_reservation.group_stock_commitment",
        )
        cls.other_committer = new_test_user(
            cls.env,
            login="qs_eng_other_committer",
            groups="qs_stock_reservation.group_stock_commitment",
        )
        cls.stock_user = new_test_user(
            cls.env, login="qs_eng_stock_user", groups="stock.group_stock_user"
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_eng_stock_manager", groups="stock.group_stock_manager"
        )

    def _stock(self, product, qty, lot=None):
        self.env["stock.quant"]._update_available_quantity(
            product, self.stock_loc, qty, lot_id=lot
        )

    def _quant_reserved(self, product, lot=None):
        quants = self.env["stock.quant"]._gather(product, self.stock_loc, lot_id=lot)
        return sum(quants.mapped("reserved_quantity"))

    def _commitment(self, lines, user=None):
        env = self.env(user=user or self.committer)
        return env["qs.stock.commitment"].create(
            {
                "origin": "SO-T6",
                "line_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "lot_id": lot.id if lot else False,
                            "location_id": self.stock_loc.id,
                            "quantity": qty,
                        }
                    )
                    for product, qty, lot in lines
                ],
            }
        )

    def _availability(self, product, lot):
        self.env.flush_all()
        return self.env["qs.stock.commitment.availability"].search(
            [
                ("product_id", "=", product.id),
                ("lot_id", "=", lot.id),
                ("location_id", "=", self.stock_loc.id),
            ]
        )

    # 1. trial T6: first committed, first served

    def test_commit_lot_reserves_and_view_splits(self):
        self._stock(self.product, 100, self.lot_a)
        commitment = self._commitment([(self.product, 60, self.lot_a)])
        commitment.action_commit()
        self.assertEqual(commitment.state, "committed")
        reservation = commitment.line_ids.reservation_id
        self.assertEqual(reservation.state, "assigned")
        self.assertEqual(reservation.quantity, 60)
        self.assertEqual(reservation.restrict_lot_id, self.lot_a)
        self.assertEqual(reservation.location_id, self.stock_loc)
        self.assertFalse(reservation.date_validity)
        self.assertEqual(reservation.move_line_ids.lot_id, self.lot_a)
        concurrent = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 100,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.customers.id,
                "restrict_lot_id": self.lot_a.id,
            }
        )
        concurrent._action_confirm()
        concurrent._action_assign()
        self.assertEqual(concurrent.quantity, 40)
        row = self._availability(self.product, self.lot_a)
        self.assertRecordValues(
            row,
            [
                {
                    "company_id": self.company.id,
                    "physical_qty": 100,
                    "committed_qty": 60,
                    "other_reserved_qty": 40,
                    "available_qty": 0,
                }
            ],
        )

    # 2. without a lot, Odoo picks the lots

    def test_commit_without_lot_over_two_lots(self):
        self._stock(self.product, 20, self.lot_a)
        self._stock(self.product, 20, self.lot_b)
        commitment = self._commitment([(self.product, 30, None)])
        commitment.action_commit()
        reservation = commitment.line_ids.reservation_id
        self.assertEqual(reservation.state, "assigned")
        self.assertFalse(reservation.restrict_lot_id)
        self.assertEqual(sum(reservation.move_line_ids.mapped("quantity")), 30)
        self.assertLessEqual(
            set(reservation.move_line_ids.lot_id.ids), {self.lot_a.id, self.lot_b.id}
        )
        committed = self._availability(self.product, self.lot_a).committed_qty
        committed += self._availability(self.product, self.lot_b).committed_qty
        self.assertEqual(committed, 30)

    # 3. short of stock: nothing reserved, still a draft

    def test_commit_short_of_stock_reserves_nothing(self):
        self._stock(self.plain, 50)
        self._stock(self.product, 10, self.lot_a)
        commitment = self._commitment(
            [(self.plain, 5, None), (self.product, 30, self.lot_a)]
        )
        # Caught without assertRaises' savepoint: the commit's own savepoint
        # drops the reservation already made for the first line.
        message = ""
        try:
            commitment.action_commit()
        except UserError as error:
            message = str(error)
        else:
            self.fail("Committing more than the stock must fail.")
        for part in ("Wool", "LOT-A", "30", "10"):
            self.assertIn(part, message)
        self.assertEqual(commitment.state, "draft")
        self.assertEqual(set(commitment.line_ids.mapped("state")), {"draft"})
        self.assertFalse(commitment.line_ids.reservation_id)
        self.assertFalse(
            self.env["stock.reservation"].search(
                [("product_id", "in", (self.plain.id, self.product.id))]
            )
        )
        self.assertEqual(self._quant_reserved(self.plain), 0)
        self.assertEqual(self._quant_reserved(self.product, self.lot_a), 0)

    def test_direct_write_reserves(self):
        self._stock(self.product, 10, self.lot_a)
        commitment = self._commitment([(self.product, 10, self.lot_a)])
        commitment.write({"state": "committed"})
        self.assertEqual(commitment.line_ids.reservation_id.state, "assigned")
        self.assertEqual(self._quant_reserved(self.product, self.lot_a), 10)

    # 4. release and cancel free the lot; a handed-over one is not released

    def test_release_and_cancel_free_the_lot(self):
        self._stock(self.product, 100, self.lot_a)
        for action, state in (("action_release", "released"), ("action_cancel", "cancelled")):
            with self.subTest(action=action):
                commitment = self._commitment([(self.product, 60, self.lot_a)])
                commitment.action_commit()
                self.assertEqual(self._quant_reserved(self.product, self.lot_a), 60)
                getattr(commitment, action)()
                self.assertEqual(commitment.state, state)
                self.assertEqual(set(commitment.line_ids.mapped("state")), {state})
                self.assertEqual(commitment.line_ids.reservation_id.state, "cancel")
                self.assertEqual(self._quant_reserved(self.product, self.lot_a), 0)
                self.assertEqual(
                    self._availability(self.product, self.lot_a).available_qty, 100
                )

    def test_cancel_draft_reserves_nothing(self):
        commitment = self._commitment([(self.product, 60, self.lot_a)])
        commitment.action_cancel()
        self.assertEqual(commitment.state, "cancelled")
        self.assertFalse(commitment.line_ids.reservation_id)

    def test_handed_over_not_released(self):
        self._stock(self.product, 100, self.lot_a)
        commitment = self._commitment([(self.product, 60, self.lot_a)])
        commitment.action_commit()
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.customers.id,
            }
        )
        # superuser: the handover belongs to the next task.
        commitment.sudo().line_ids.write(
            {"state": "handed_over", "handover_move_id": move.id}
        )
        commitment.sudo().write({"state": "handed_over"})
        for action in ("action_release", "action_cancel"):
            with self.subTest(action=action), self.assertRaises(UserError):
                getattr(commitment.with_user(self.stock_manager), action)()
        self.assertEqual(commitment.state, "handed_over")
        self.assertEqual(commitment.line_ids.reservation_id.state, "assigned")

    # 5. alert: once, at the alert date, never a release

    def _run_alert_cron(self):
        cron = self.env.ref("qs_stock_reservation.ir_cron_commitment_alert_review")
        # The cron runs on a new cursor: share the test transaction.
        with self.registry_test_mode():
            cron.method_direct_trigger()

    def _alerts(self, commitment):
        return self.env["mail.activity"].search(
            [
                ("res_model", "=", "qs.stock.commitment"),
                ("res_id", "=", commitment.id),
                (
                    "activity_type_id",
                    "=",
                    self.env.ref(
                        "qs_stock_reservation.mail_activity_type_commitment_review"
                    ).id,
                ),
            ]
        )

    def test_default_alert_date_from_company(self):
        today = fields.Date.context_today(self.env.user)
        self.assertEqual(self.company.qs_commitment_alert_days, 90)
        self._stock(self.product, 100, self.lot_a)
        commitment = self._commitment([(self.product, 10, self.lot_a)])
        commitment.action_commit()
        self.assertEqual(commitment.alert_date, today + timedelta(days=90))
        settings = self.env["res.config.settings"].create(
            {"qs_commitment_alert_days": 10}
        )
        settings.execute()
        self.assertEqual(self.company.qs_commitment_alert_days, 10)
        second = self._commitment([(self.product, 10, self.lot_a)])
        second.action_commit()
        self.assertEqual(second.alert_date, today + timedelta(days=10))
        kept = self._commitment([(self.product, 10, self.lot_a)])
        kept.alert_date = today + timedelta(days=3)
        kept.action_commit()
        self.assertEqual(kept.alert_date, today + timedelta(days=3))

    def test_cron_alerts_once_and_never_releases(self):
        today = fields.Date.context_today(self.env.user)
        self._stock(self.product, 100, self.lot_a)
        commitment = self._commitment([(self.product, 60, self.lot_a)])
        commitment.action_commit()
        commitment.alert_date = today + timedelta(days=1)
        self._run_alert_cron()
        self.assertFalse(self._alerts(commitment))
        commitment.alert_date = today
        self._run_alert_cron()
        self._run_alert_cron()
        alert = self._alerts(commitment)
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.user_id, self.committer)
        self.assertEqual(alert.date_deadline, today)
        self.assertEqual(commitment.state, "committed")
        reservation = commitment.line_ids.reservation_id
        self.assertEqual(reservation.state, "assigned")
        self.assertFalse(reservation.date_validity)
        self.assertEqual(self._quant_reserved(self.product, self.lot_a), 60)

    # 6. rights

    def test_rights(self):
        self._stock(self.product, 100, self.lot_a)
        draft = self._commitment([(self.product, 10, self.lot_a)])
        with self.assertRaises(UserError):
            draft.with_user(self.stock_user).action_commit()
        self.assertEqual(draft.state, "draft")
        self.assertFalse(draft.line_ids.reservation_id)

        by_author = self._commitment([(self.product, 10, self.lot_a)])
        by_author.action_commit()
        with self.assertRaises(UserError):
            by_author.with_user(self.other_committer).action_release()
        self.assertEqual(by_author.state, "committed")
        by_author.action_release()
        self.assertEqual(by_author.state, "released")

        by_manager = self._commitment([(self.product, 10, self.lot_a)])
        by_manager.action_commit()
        by_manager.with_user(self.stock_manager).action_release()
        self.assertEqual(by_manager.state, "released")
        self.assertEqual(self._quant_reserved(self.product, self.lot_a), 0)

    def test_availability_company_rule(self):
        other_company = self.env["res.company"].create({"name": "Other stock company"})
        other_loc = self.env["stock.warehouse"].search(
            [("company_id", "=", other_company.id)], limit=1
        ).lot_stock_id
        self.env["stock.quant"]._update_available_quantity(self.plain, other_loc, 5)
        self._stock(self.plain, 7)
        self.env.flush_all()
        rows = (
            self.env["qs.stock.commitment.availability"]
            .with_user(self.stock_manager)
            .search([("product_id", "=", self.plain.id)])
        )
        self.assertEqual(rows.location_id, self.stock_loc)
        self.assertEqual(rows.physical_qty, 7)

    def test_shared_location_in_availability(self):
        shared = self.env["stock.location"].create(
            {
                "name": "Shared bay",
                "usage": "internal",
                "company_id": False,
            }
        )
        self.env["stock.quant"]._update_available_quantity(self.plain, shared, 4)
        # Another company commits from the shared location.
        other_company = self.env["res.company"].create({"name": "Other shared company"})
        other_committer = new_test_user(
            self.env,
            login="qs_eng_shared_committer",
            groups="qs_stock_reservation.group_stock_commitment",
            company_id=other_company.id,
            company_ids=[Command.set(other_company.ids)],
        )
        commitment = (
            self.env["qs.stock.commitment"]
            .with_user(other_committer)
            .create(
                {
                    "origin": "SO-SHARED",
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.plain.id,
                                "location_id": shared.id,
                                "quantity": 3,
                            }
                        )
                    ],
                }
            )
        )
        commitment.action_commit()
        self.env.flush_all()
        rows = (
            self.env["qs.stock.commitment.availability"]
            .with_user(self.stock_manager)
            .search([("product_id", "=", self.plain.id)])
        )
        self.assertEqual(rows.location_id, shared)
        # This company sees the stock, never the other company's commitment.
        self.assertRecordValues(
            rows,
            [
                {
                    "physical_qty": 4,
                    "committed_qty": 0,
                    "other_reserved_qty": 3,
                    "available_qty": 1,
                }
            ],
        )

    def test_other_todo_does_not_hide_alert(self):
        today = fields.Date.context_today(self.env.user)
        self._stock(self.product, 100, self.lot_a)
        commitment = self._commitment([(self.product, 60, self.lot_a)])
        commitment.action_commit()
        commitment.activity_schedule(
            "mail.mail_activity_data_todo", user_id=self.committer.id
        )
        commitment.alert_date = today
        self._run_alert_cron()
        alert = self._alerts(commitment)
        self.assertEqual(len(alert), 1)
        # Reassigned to someone else, the open alert still counts.
        alert.user_id = self.stock_manager
        self._run_alert_cron()
        self.assertEqual(len(self._alerts(commitment)), 1)

    def test_reservation_held_by_commitment(self):
        self._stock(self.product, 100, self.lot_a)
        commitment = self._commitment([(self.product, 60, self.lot_a)])
        commitment.action_commit()
        reservation = commitment.line_ids.reservation_id.with_user(self.stock_manager)
        move = reservation.move_id
        attempts = {
            "release": reservation.release_reserve,
            "quantity": lambda: reservation.write({"product_uom_qty": 10}),
            "unlink": reservation.unlink,
            "move quantity": lambda: move.write({"product_uom_qty": 10}),
            "move cancel": move._action_cancel,
        }
        move_line = move.move_line_ids
        self.assertTrue(move_line)
        attempts["line quantity"] = lambda: move_line.write({"quantity": 0})
        attempts["line unlink"] = move_line.unlink
        attempts["move unit"] = lambda: move.write(
            {"uom_id": self.env.ref("uom.product_uom_gram").id}
        )
        attempts["line create"] = lambda: self.env["stock.move.line"].with_user(
            self.stock_manager
        ).create(
            {
                "move_id": move.id,
                "product_id": self.product.id,
                "lot_id": self.lot_a.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": move.location_dest_id.id,
                "quantity": 5,
            }
        )
        attempts["line unit"] = lambda: move_line.write(
            {"uom_id": self.env.ref("uom.product_uom_gram").id}
        )
        # A caller's context never stands for Odoo's own freeing.
        attempts["line quantity, forged context"] = lambda: move_line.with_context(
            qs_free_reservation=True
        ).write({"quantity": 0})
        for label, attempt in attempts.items():
            with self.subTest(attempt=label), self.assertRaises(UserError):
                attempt()
        self.assertEqual(reservation.state, "assigned")
        self.assertEqual(self._quant_reserved(self.product, self.lot_a), 60)
        commitment.action_release()
        self.assertEqual(self._quant_reserved(self.product, self.lot_a), 0)

    def test_availability_row_opens_read_only_form(self):
        """A row of the availability list opens its line in a form that refuses create,
        edit and delete (level 1 of 25 October 2026: without it a row opened nothing)."""
        action = self.env.ref("qs_stock_reservation.qs_stock_commitment_availability_action")
        self.assertEqual(action.view_mode.split(","), ["list", "form"])
        Availability = self.env["qs.stock.commitment.availability"]
        arch = etree.fromstring(Availability.get_view(view_type="form")["arch"])
        for flag in ("create", "edit", "delete"):
            self.assertEqual(arch.get(flag), "false", flag)
        self._stock(self.product, 100, self.lot_a)
        self._commitment([(self.product, 60, self.lot_a)]).action_commit()
        form = Form(self._availability(self.product, self.lot_a))
        self.assertEqual(form.lot_id, self.lot_a)
        self.assertEqual(form.committed_qty, 60)
        self.assertEqual(form.available_qty, 40)
