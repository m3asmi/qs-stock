# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from psycopg2.errors import NotNullViolation

from odoo import SUPERUSER_ID, Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestStockCommitment(BaseCommon):
    # Odoo 20.0's BaseCommon runs each test as a user holding only
    # base.group_user: the scenarios run as the superuser, the rights only
    # through with_user().
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.stock_loc = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        ).lot_stock_id
        cls.product = cls.env["product.product"].create(
            {"name": "Plain board", "is_storable": True}
        )
        cls.product_lot = cls.env["product.product"].create(
            {"name": "Lot board", "is_storable": True, "tracking": "lot"}
        )
        cls.other_lot_product = cls.env["product.product"].create(
            {"name": "Other lot board", "is_storable": True, "tracking": "lot"}
        )
        cls.lot_a, cls.lot_b, cls.foreign_lot = cls.env["stock.lot"].create(
            [
                {"name": "LOT-A", "product_id": cls.product_lot.id},
                {"name": "LOT-B", "product_id": cls.product_lot.id},
                {"name": "LOT-X", "product_id": cls.other_lot_product.id},
            ]
        )
        # Committing reserves stock since 20.0.1.1.0: enough for every scenario.
        quants = cls.env["stock.quant"]
        quants._update_available_quantity(cls.product, cls.stock_loc, 1000)
        quants._update_available_quantity(
            cls.product_lot, cls.stock_loc, 1000, lot_id=cls.lot_a
        )
        cls.committer = new_test_user(
            cls.env,
            login="qs_committer",
            groups="qs_stock_reservation.group_stock_commitment",
        )
        cls.stock_user = new_test_user(
            cls.env, login="qs_stock_user", groups="stock.group_stock_user"
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_stock_manager", groups="stock.group_stock_manager"
        )

    def _commitment(self, env=None, **vals):
        env = env or self.env
        return env["qs.stock.commitment"].create(
            {
                "origin": "SO-TEST",
                "line_ids": [
                    Command.create(
                        {
                            "product_id": self.product_lot.id,
                            "lot_id": self.lot_a.id,
                            "location_id": self.stock_loc.id,
                            "quantity": 10,
                        }
                    ),
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "location_id": self.stock_loc.id,
                            "quantity": 5,
                        }
                    ),
                ],
                **vals,
            }
        )

    # 1. creation

    def test_create_draft_with_two_lines(self):
        commitment = self._commitment(res_model="res.partner", res_id=1)
        self.assertEqual(commitment.state, "draft")
        self.assertNotEqual(commitment.name, "New")
        self.assertTrue(commitment.name.startswith("COMMIT/"))
        self.assertEqual(commitment.user_id, self.env.user)
        self.assertEqual(commitment.company_id, self.company)
        lot_line, plain_line = commitment.line_ids.sorted("id")
        self.assertEqual(lot_line.lot_id, self.lot_a)
        self.assertFalse(plain_line.lot_id)
        self.assertEqual(plain_line.uom_id, self.product.uom_id)
        self.assertEqual(set(commitment.line_ids.mapped("state")), {"draft"})
        self.assertEqual(commitment.line_ids.company_id, self.company)

    def test_refuse_create_out_of_draft(self):
        commitments = self.env["qs.stock.commitment"]
        lines = self.env["qs.stock.commitment.line"]
        draft = self._commitment()
        commitments_before = commitments.search_count([])
        lines_before = lines.search_count([])
        env = self.env(user=self.committer)
        for state in ("committed", "handed_over", "released", "cancelled"):
            with self.subTest(state=state):
                with self.assertRaisesRegex(UserError, "commitment is created in draft"):
                    self._commitment(env=env, state=state)
                with self.assertRaisesRegex(UserError, "commitment line is created in draft"):
                    env["qs.stock.commitment.line"].create(
                        {
                            "commitment_id": draft.id,
                            "product_id": self.product.id,
                            "location_id": self.stock_loc.id,
                            "quantity": 1,
                            "state": state,
                        }
                    )
                self.assertEqual(commitments.search_count([]), commitments_before)
                self.assertEqual(lines.search_count([]), lines_before)
        self.assertEqual(len(draft.line_ids), 2)

    # 2. constraints

    def test_refuse_zero_quantity(self):
        with self.assertRaises(ValidationError):
            self.env["qs.stock.commitment"].create(
                {
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "location_id": self.stock_loc.id,
                                "quantity": 0,
                            }
                        )
                    ]
                }
            )

    def test_refuse_lot_of_another_product(self):
        commitment = self._commitment()
        with self.assertRaises(ValidationError):
            commitment.line_ids[0].lot_id = self.foreign_lot

    # 3. lines frozen out of draft, no way back to draft

    def test_committed_lines_frozen(self):
        commitment = self._commitment()
        commitment.action_commit()
        self.assertEqual(commitment.state, "committed")
        self.assertEqual(set(commitment.line_ids.mapped("state")), {"committed"})
        line = commitment.line_ids[0]
        for vals in (
            {"product_id": self.product.id, "lot_id": False},
            {"lot_id": self.lot_b.id},
            {"quantity": 3},
        ):
            with self.subTest(vals=vals), self.assertRaises(UserError):
                line.write(vals)
        with self.assertRaises(UserError):
            commitment.write(
                {
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "location_id": self.stock_loc.id,
                                "quantity": 1,
                            }
                        )
                    ]
                }
            )
        with self.assertRaises(UserError):
            line.unlink()
        self.assertEqual(len(commitment.line_ids), 2)
        self.assertEqual(line.quantity, 10)

    def test_no_forced_return_to_draft(self):
        commitment = self._commitment()
        commitment.action_commit()
        with self.assertRaises(UserError):
            commitment.write({"state": "draft"})
        with self.assertRaises(UserError):
            commitment.line_ids[0].write({"state": "draft"})
        commitment.action_release()
        with self.assertRaises(UserError):
            commitment.write({"state": "draft"})
        self.assertEqual(commitment.state, "released")

    def test_draft_lines_editable(self):
        commitment = self._commitment()
        line = commitment.line_ids[1]
        line.quantity = 7
        line.unlink()
        self.assertEqual(len(commitment.line_ids), 1)

    # 4. rights and company rule

    def test_commitment_group_creates_and_commits(self):
        commitment = self._commitment(env=self.env(user=self.committer))
        commitment.action_commit()
        self.assertEqual(commitment.state, "committed")
        # Released or cancelled by its author or an inventory administrator only.
        other_committer = new_test_user(
            self.env,
            login="qs_other_committer",
            groups="qs_stock_reservation.group_stock_commitment",
        )
        as_other = commitment.with_user(other_committer)
        with self.assertRaises(UserError):
            as_other.action_release()
        with self.assertRaises(UserError):
            as_other.action_cancel()
        self.assertEqual(commitment.state, "committed")
        commitment.action_cancel()
        self.assertEqual(commitment.state, "cancelled")

    def test_commitment_group_deletes_draft_or_cancelled(self):
        # Acceptance replay of 25 October 2026: no group could delete a commitment.
        as_committer = self.env(user=self.committer)
        draft = self._commitment(env=as_committer)
        cancelled = self._commitment(env=as_committer)
        cancelled.action_cancel()
        committed = self._commitment(env=as_committer)
        committed.action_commit()
        (draft | cancelled).unlink()
        self.assertFalse((draft | cancelled).exists())
        with self.assertRaisesRegex(UserError, "draft or cancelled"):
            committed.unlink()
        self.assertTrue(committed.exists())
        other = self._commitment(env=as_committer)
        with self.assertRaises(AccessError):
            other.with_user(self.stock_manager).unlink()
        self.assertTrue(other.exists())

    def test_stock_user_reads_only(self):
        commitment = self._commitment()
        as_user = commitment.with_user(self.stock_user)
        self.assertEqual(as_user.name, commitment.name)
        self.assertEqual(len(as_user.line_ids), 2)
        with self.assertRaises(AccessError):
            as_user.write({"origin": "changed"})
        with self.assertRaises(AccessError):
            as_user.line_ids[0].write({"quantity": 2})
        with self.assertRaises(AccessError):
            self._commitment(env=self.env(user=self.stock_user))

    def test_stock_manager_releases_and_cancels(self):
        released = self._commitment()
        cancelled = self._commitment()
        released.action_commit()
        released.with_user(self.stock_manager).action_release()
        cancelled.with_user(self.stock_manager).action_cancel()
        self.assertEqual(released.state, "released")
        self.assertEqual(set(released.line_ids.mapped("state")), {"released"})
        self.assertEqual(cancelled.state, "cancelled")
        self.assertEqual(set(cancelled.line_ids.mapped("state")), {"cancelled"})

    def test_stock_manager_does_not_modify(self):
        # Creating and modifying belong to the Stock Commitments privilege:
        # the administrator only releases and cancels, even another's draft.
        draft = self._commitment(env=self.env(user=self.committer))
        line = draft.line_ids[0]
        as_manager = draft.with_user(self.stock_manager)
        for record, vals in (
            (line, {"quantity": 3}),
            (line, {"location_id": self.stock_loc.id}),
            (draft, {"origin": "CHANGED"}),
            (draft, {"alert_date": "2026-12-31"}),
        ):
            with self.subTest(model=record._name, vals=vals):
                with self.assertRaisesRegex(AccessError, "Stock Commitments privilege"):
                    record.with_user(self.stock_manager).write(vals)
        self.assertEqual(line.quantity, 10)
        self.assertEqual(draft.origin, "SO-TEST")
        self.assertFalse(draft.alert_date)
        # The chatter stays open to him.
        as_manager.message_post(body="Seen by the warehouse")
        as_manager.action_cancel()
        self.assertEqual(draft.state, "cancelled")
        self.assertEqual(set(draft.line_ids.mapped("state")), {"cancelled"})

    def test_no_handover_by_hand(self):
        commitment = self._commitment()
        commitment.action_commit()
        with self.assertRaises(UserError):
            commitment.with_user(self.committer).write({"state": "handed_over"})

    def test_company_rule(self):
        other_company = self.env["res.company"].create({"name": "Other company"})
        other_loc = self.env["stock.warehouse"].search(
            [("company_id", "=", other_company.id)], limit=1
        ).lot_stock_id
        foreign = self.env["qs.stock.commitment"].create(
            {
                "company_id": other_company.id,
                "line_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "location_id": other_loc.id,
                            "quantity": 1,
                        }
                    )
                ],
            }
        )
        for user in (self.committer, self.stock_manager):
            with self.subTest(user=user.login):
                Commitment = self.env["qs.stock.commitment"].with_user(user)
                self.assertFalse(Commitment.search([("id", "=", foreign.id)]))
                with self.assertRaises(AccessError):
                    foreign.with_user(user).read(["name"])
                with self.assertRaises(AccessError):
                    foreign.with_user(user).write({"origin": "changed"})
                with self.assertRaises(AccessError):
                    foreign.line_ids.with_user(user).read(["quantity"])

    # header frozen out of draft, commit without lines, company consistency

    def test_direct_write_cannot_commit_empty(self):
        empty = self.env["qs.stock.commitment"].create({"origin": "EMPTY"})
        with self.assertRaises(UserError):
            empty.with_user(self.committer).write({"state": "committed"})
        with self.assertRaises(UserError):
            empty.write({"state": "committed"})
        self.assertEqual(empty.state, "draft")

    def test_header_frozen_out_of_draft(self):
        other_company, _loc = self._other_company_stock()
        partner = self.env["res.partner"].create({"name": "Some partner"})
        commitment = self._commitment(env=self.env(user=self.committer))
        commitment.write({"origin": "SO-EDIT", "partner_id": partner.id})
        commitment.action_commit()
        for user in (self.committer, self.stock_manager):
            for vals in (
                {"company_id": other_company.id},
                {"partner_id": False},
                {"res_model": "res.partner"},
                {"res_id": 7},
                {"origin": "changed"},
                {"user_id": user.id},
            ):
                with self.subTest(user=user.login, vals=vals):
                    with self.assertRaises(UserError):
                        commitment.with_user(user).write(vals)
        commitment.with_user(self.committer).alert_date = "2026-12-31"
        commitment.with_user(self.committer).message_post(body="Still needed")
        self.assertEqual(commitment.origin, "SO-EDIT")
        self.assertEqual(commitment.partner_id, partner)
        self.assertEqual(commitment.company_id, self.company)
        self.assertEqual(str(commitment.alert_date), "2026-12-31")

    def test_company_change_checks_lines(self):
        other_company, _loc = self._other_company_stock()
        commitment = self._commitment()
        # A user never changes the company, even of a draft.
        with self.assertRaisesRegex(UserError, "cannot be changed"):
            commitment.with_user(self.committer).write({"company_id": other_company.id})
        # Server code may, and the lines' lot and location are checked against it.
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            commitment.sudo().write({"company_id": other_company.id})
        self.assertEqual(commitment.company_id, self.company)

    # system fields, header and line states, server-side domains

    def _other_company_stock(self):
        other_company = self.env["res.company"].create({"name": "Third company"})
        return other_company, self.env["stock.warehouse"].search(
            [("company_id", "=", other_company.id)], limit=1
        ).lot_stock_id

    def _handover_move(self):
        return self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            }
        )

    def test_system_fields_set_in_sudo_only(self):
        commitment = self._commitment(env=self.env(user=self.committer))
        line = commitment.line_ids[1]
        reservation = self.env["stock.reservation"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "location_id": self.stock_loc.id,
            }
        )
        move = reservation.move_id
        for vals in ({"reservation_id": reservation.id}, {"handover_move_id": move.id}):
            with self.subTest(vals=vals), self.assertRaises(AccessError):
                line.write(vals)
        with self.assertRaises(AccessError):
            line.create(
                {
                    "commitment_id": commitment.id,
                    "product_id": self.product.id,
                    "location_id": self.stock_loc.id,
                    "quantity": 1,
                    "reservation_id": reservation.id,
                }
            )
        line.sudo().write(
            {"reservation_id": reservation.id, "handover_move_id": move.id}
        )
        self.assertEqual(line.reservation_id, reservation)
        self.assertEqual(line.handover_move_id, move)

    def test_system_fields_company_checked(self):
        other_company, other_loc = self._other_company_stock()
        foreign_move = self.env["stock.move"].create(
            {
                "company_id": other_company.id,
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "location_id": other_loc.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            }
        )
        line = self._commitment().line_ids[0]
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            line.sudo().write({"handover_move_id": foreign_move.id})

    def test_line_state_follows_header(self):
        commitment = self._commitment()
        commitment.action_commit()
        line = commitment.line_ids[0]
        for user, state in (
            (self.committer, "cancelled"),
            (self.committer, "handed_over"),
            (self.stock_manager, "released"),
            (self.stock_manager, "cancelled"),
        ):
            with self.subTest(user=user.login, state=state):
                with self.assertRaises(UserError):
                    line.with_user(user).write({"state": state})
        self.assertEqual(set(commitment.line_ids.mapped("state")), {"committed"})

    def test_header_change_refused_when_a_line_cannot_follow(self):
        commitment = self._commitment()
        commitment.action_commit()
        handed, other = commitment.line_ids.sorted("id")
        # superuser: one line handed over
        handed.write(
            {"state": "handed_over", "handover_move_id": self._handover_move().id}
        )
        for action in ("action_release", "action_cancel"):
            with self.subTest(action=action), self.assertRaises(UserError):
                getattr(commitment.with_user(self.stock_manager), action)()
        self.assertEqual(commitment.state, "committed")
        self.assertEqual(handed.state, "handed_over")
        self.assertEqual(other.state, "committed")
        # Not every line handed over: the commitment is not either.
        with self.assertRaises(UserError):
            commitment.write({"state": "handed_over"})
        other.write(
            {"state": "handed_over", "handover_move_id": self._handover_move().id}
        )
        commitment.write({"state": "handed_over"})
        self.assertEqual(commitment.state, "handed_over")

    def test_refuse_non_storable_product(self):
        service = self.env["product.product"].create(
            {"name": "Cutting service", "type": "service"}
        )
        consumable = self.env["product.product"].create(
            {"name": "Glue", "type": "consu", "is_storable": False}
        )
        commitment = self._commitment()
        for product in (service, consumable):
            with self.subTest(product=product.name):
                with self.assertRaises(ValidationError):
                    commitment.line_ids[1].product_id = product

    def test_refuse_non_internal_location(self):
        commitment = self._commitment()
        for xmlid in (
            "stock.stock_location_customers",
            "stock.stock_location_suppliers",
        ):
            with self.subTest(location=xmlid), self.assertRaises(ValidationError):
                commitment.line_ids[1].location_id = self.env.ref(xmlid)

    def test_location_required_never_filled(self):
        commitment = self._commitment()
        with mute_logger("odoo.sql_db"), self.assertRaises(NotNullViolation):
            commitment.write(
                {
                    "line_ids": [
                        Command.create({"product_id": self.product.id, "quantity": 1})
                    ]
                }
            )

    def test_handover_needs_move(self):
        commitment = self._commitment()
        commitment.action_commit()
        line = commitment.line_ids[0]
        with self.assertRaises(UserError):
            line.write({"state": "handed_over"})
        with self.assertRaises(UserError):
            line.write({"state": "handed_over", "handover_move_id": False})
        self.assertEqual(line.state, "committed")
        move = self._handover_move()
        line.write({"state": "handed_over", "handover_move_id": move.id})
        self.assertEqual(line.state, "handed_over")
        self.assertEqual(line.handover_move_id, move)

    # 5. personal defaults and default_* context keys

    def _set_personal_default(self, model, field_name, value):
        # The committer sets it for himself, as the interface lets every internal user do.
        self.env["ir.default"].with_user(self.committer).set(
            model, field_name, value, user_id=True
        )

    def test_personal_default_state_gives_a_draft(self):
        self._set_personal_default("qs.stock.commitment", "state", "committed")
        self._set_personal_default("qs.stock.commitment", "name", "REF-INVENTED")
        self._set_personal_default("qs.stock.commitment.line", "state", "committed")
        env = self.env(user=self.committer)
        defaults = env["qs.stock.commitment"].default_get(["state", "name"])
        self.assertEqual(defaults["state"], "draft")
        self.assertNotEqual(defaults["name"], "REF-INVENTED")
        commitment = self._commitment(env=env)
        self.assertEqual(commitment.state, "draft")
        self.assertTrue(commitment.name.startswith("COMMIT/"))
        self.assertEqual(set(commitment.line_ids.mapped("state")), {"draft"})
        self.assertFalse(commitment.line_ids.reservation_id)
        # The workflow still commits it, and reserves its stock.
        commitment.action_commit()
        self.assertEqual(commitment.state, "committed")
        self.assertEqual(set(commitment.line_ids.mapped("state")), {"committed"})
        self.assertEqual(
            set(commitment.line_ids.reservation_id.mapped("state")), {"assigned"}
        )

    def test_context_default_state_gives_a_draft(self):
        env = self.env(
            user=self.committer,
            context=dict(
                self.env.context, default_state="committed", default_name="REF-INVENTED"
            ),
        )
        commitment = self._commitment(env=env)
        self.assertEqual(commitment.state, "draft")
        self.assertTrue(commitment.name.startswith("COMMIT/"))
        self.assertEqual(set(commitment.line_ids.mapped("state")), {"draft"})
        # The commit and the release run under the same context: its
        # default_* keys never reach the reservations and their stock moves.
        commitment.action_commit()
        self.assertEqual(commitment.state, "committed")
        reservations = commitment.line_ids.reservation_id
        self.assertEqual(len(reservations), 2)
        self.assertEqual(set(reservations.mapped("state")), {"assigned"})
        commitment.action_release()
        self.assertEqual(commitment.state, "released")
        self.assertEqual(set(reservations.mapped("state")), {"cancel"})

    def test_line_system_fields_never_from_defaults(self):
        other = self._commitment()
        other.action_commit()
        reservation = other.line_ids[0].reservation_id
        move = self._handover_move()
        line_model = "qs.stock.commitment.line"
        self._set_personal_default(line_model, "reservation_id", reservation.id)
        self._set_personal_default(line_model, "handover_move_id", move.id)
        commitment = self._commitment(env=self.env(user=self.committer))
        self.assertRecordValues(
            commitment.line_ids,
            [{"state": "draft", "reservation_id": False, "handover_move_id": False}] * 2,
        )
        env = self.env(
            user=self.committer,
            context=dict(
                self.env.context,
                default_reservation_id=reservation.id,
                default_handover_move_id=move.id,
            ),
        )
        line = env[line_model].create(
            {
                "commitment_id": commitment.id,
                "product_id": self.product.id,
                "location_id": self.stock_loc.id,
                "quantity": 1,
            }
        )
        self.assertFalse(line.reservation_id)
        self.assertFalse(line.handover_move_id)
        # The other commitment's reservation is left alone.
        commitment.action_cancel()
        self.assertEqual(reservation.state, "assigned")

    # 6. author, set by the server

    def _other_author(self):
        return new_test_user(
            self.env,
            login="qs_named_author",
            groups="qs_stock_reservation.group_stock_commitment",
        )

    def test_author_from_vals_is_the_caller(self):
        other = self._other_author()
        commitment = self._commitment(env=self.env(user=self.committer), user_id=other.id)
        self.assertEqual(commitment.user_id, self.committer)
        # The user named as author is not the one who releases it.
        commitment.with_user(self.committer).action_commit()
        with self.assertRaisesRegex(UserError, "Only its author"):
            commitment.with_user(other).action_release()
        self.assertEqual(commitment.state, "committed")

    def test_author_from_context_default_is_the_caller(self):
        other = self._other_author()
        env = self.env(
            user=self.committer,
            context=dict(self.env.context, default_user_id=other.id),
        )
        commitment = self._commitment(env=env)
        self.assertEqual(commitment.user_id, self.committer)

    def test_author_from_personal_default_is_the_caller(self):
        other = self._other_author()
        self._set_personal_default("qs.stock.commitment", "user_id", other.id)
        commitment = self._commitment(env=self.env(user=self.committer))
        self.assertEqual(commitment.user_id, self.committer)

    def test_author_from_vals_and_personal_default_is_the_caller(self):
        # Another author sent both ways at once, as an RPC call of a real user can.
        other = self._other_author()
        self._set_personal_default("qs.stock.commitment", "user_id", other.id)
        commitment = (
            self.env["qs.stock.commitment"]
            .with_user(self.committer)
            .create(
                {
                    "origin": "SO-RPC",
                    "user_id": other.id,
                    "line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "location_id": self.stock_loc.id,
                                "quantity": 1,
                            }
                        )
                    ],
                }
            )
        )
        self.assertEqual(commitment.user_id.id, self.committer.id)

    def test_superuser_keeps_the_author_sent(self):
        # Server code (textile's knitting order) creates as the superuser and
        # names the caller as author.
        as_superuser = self.env["qs.stock.commitment"].with_user(SUPERUSER_ID).sudo()
        commitment = self._commitment(env=as_superuser.env, user_id=self.committer.id)
        self.assertEqual(commitment.user_id, self.committer)
        other = self._other_author()
        commitment.with_user(SUPERUSER_ID).sudo().write({"user_id": other.id})
        self.assertEqual(commitment.user_id, other)

    def test_author_not_changed_by_write(self):
        other = self._other_author()
        draft = self._commitment(env=self.env(user=self.committer))
        committed = self._commitment(env=self.env(user=self.committer))
        committed.with_user(self.committer).action_commit()
        for commitment in (draft, committed):
            with self.subTest(state=commitment.state):
                with self.assertRaisesRegex(AccessError, "qs_committer"):
                    commitment.with_user(self.committer).write(
                        {"user_id": other.id, "origin": "CHANGED"}
                    )
                self.assertEqual(commitment.user_id, self.committer)
                self.assertEqual(commitment.origin, "SO-TEST")
        # The same author written again is no change.
        draft.with_user(self.committer).write(
            {"user_id": self.committer.id, "origin": "SAME-AUTHOR"}
        )
        self.assertEqual(draft.user_id, self.committer)
        self.assertEqual(draft.origin, "SAME-AUTHOR")

    def test_copy_has_the_caller_as_author(self):
        other = self._other_author()
        original = self._commitment(env=self.env(user=self.committer))
        duplicate = original.with_user(other).copy()
        self.assertEqual(duplicate.user_id, other)
        self.assertEqual(original.user_id, self.committer)
