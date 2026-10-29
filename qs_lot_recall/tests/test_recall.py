# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from unittest.mock import patch

from psycopg2 import IntegrityError

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import freeze_time, tagged
from odoo.tools import mute_logger

from ..models.qs_lot_recall import RECALL_WRITE, RECALL_WRITE_KEY
from .common import at
from .common_recall import ATTESTATION, LotRecallCaseCommon


@tagged("post_install", "-at_install")
class TestLotRecall(LotRecallCaseCommon):
    def test_acceptance_cm13_ma3(self):
        """CM-13, MA-3: the recall of F1 gives 1 000 / 700 / 300 and blocks F1; F2, made
        from the same flour lot, is at the same risk; 500 returned, 150 destroyed at a
        customer with attestation and 50 unrecovered justified: the closure is accepted."""
        recall = self._open(self._alert(lots=self.lot_f1))
        line = self._line(recall)
        self.assertRecordValues(
            line,
            [{"qty_initial": 1000, "qty_distributed": 700, "qty_in_stock": 300}],
        )
        self.assertEqual(recall.state, "open")
        self.assertEqual(self.lot_f1.qs_hold_state, "blocked")
        self.assertIn(self.lot_f2, recall.same_risk_lot_ids)
        self.assertNotIn(self.lot_f1, recall.same_risk_lot_ids)
        self._return(self.delivery_one, [(self.lot_f1, 300)], at(12))
        self._return(self.delivery_two, [(self.lot_f1, 200)], at(12, 10))
        destruction = self._destroy(recall, self.customer_3, 150)
        self.assertEqual(destruction.quantity, 150)
        self.assertEqual(destruction.partner_id, self.customer_3)
        self.assertTrue(destruction.move_id.is_scrap)
        self.assertEqual(destruction.move_id.state, "done")
        self.assertEqual(self._figures(recall), (700, 500, 150, 0, 50))
        self._unrecovered(
            recall, 50, "Sold to consumers before the recall.", partner_id=self.customer_2.id
        )
        self.assertEqual(self._figures(recall), (700, 500, 150, 50, 0))
        self._close(recall)
        self.assertRecordValues(
            recall,
            [{"state": "closed", "date_closed": at(15), "closed_by_id": self.executive.id}],
        )
        self.assertRecordValues(
            line,
            [
                {
                    "closed_qty_returned": 500,
                    "closed_qty_destroyed": 150,
                    "closed_qty_unrecovered": 50,
                }
            ],
        )

    def test_closure_refused_without_the_justification_of_the_50(self):
        """CM-13, MA-3: with the 50 unrecovered units not justified, the closure is
        refused and the recall stays open; an unrecovered quantity without justification
        is not recorded."""
        recall = self._open(self._alert(lots=self.lot_f1))
        self._return(self.delivery_one, [(self.lot_f1, 300)], at(12))
        self._return(self.delivery_two, [(self.lot_f1, 200)], at(12, 10))
        self._destroy(recall, self.customer_3, 150)
        for blank in ("", "   "):
            with self.assertRaises(ValidationError):
                self._unrecovered(recall, 50, blank)
        error = self._refused(UserError, lambda: self._close(recall))
        self.assertIn("F1", str(error))
        self.env.invalidate_all()
        self.assertEqual(recall.state, "open")
        self.assertFalse(recall.date_closed)
        self.assertFalse(self._line(recall).closed_qty_returned)

    def test_a_gap_of_one_hundredth_refuses_the_closure(self):
        """The gap is compared at the decimal precision Product Unit (2 digits): 0.01
        left to account for refuses the closure; accounted for, it is accepted."""
        recall = self._open(self._alert(lots=self.lot_f1))
        self._return(self.delivery_one, [(self.lot_f1, 300)], at(12))
        self._unrecovered(recall, 399.99, "Consumed.")
        self.assertAlmostEqual(self._figures(recall)[4], 0.01, places=6)
        self._refused(UserError, lambda: self._close(recall))
        self._unrecovered(recall, 0.01, "Consumed.")
        self._close(recall)
        self.assertEqual(recall.state, "closed")

    def test_over_accounted_quantity_refuses_the_closure(self):
        """More returned, destroyed and unrecovered than distributed is a gap too."""
        recall = self._open(self._alert(lots=self.lot_f1))
        self._unrecovered(recall, 701, "Counted twice.")
        self._refused(UserError, lambda: self._close(recall))
        self.assertEqual(recall.state, "open")

    def test_closing_is_checked_on_every_write_of_the_state(self):
        """The check is in write: the superuser with a gap is refused; nobody reopens a
        recall nor closes it twice; a client never writes the state itself."""
        recall = self._open(self._alert(lots=self.lot_f1))
        self._refused(UserError, lambda: recall.write({"state": "closed"}))
        self.assertEqual(recall.state, "open")
        executive = recall.with_user(self.executive)
        self._refused(AccessError, lambda: executive.write({"state": "closed"}))
        self._refused(UserError, lambda: recall.write({"state": "open"}))
        self._unrecovered(recall, 700, "Destroyed by the customers, no attestation.")
        recall.write({"state": "closed"})
        self.assertEqual(recall.state, "closed")
        self.assertTrue(recall.date_closed)
        self._refused(UserError, lambda: recall.write({"state": "open"}))
        self._refused(UserError, lambda: recall.write({"state": "closed"}))

    def test_only_the_executive_closes(self):
        """§ 4.2: the manager prepares, the executive closes."""
        recall = self._open(self._alert(lots=self.lot_f1))
        self._unrecovered(recall, 700, "Destroyed by the customers, no attestation.")
        for user in (self.clerk, self.controller, self.deputy, self.manager):
            self._refused(AccessError, lambda user=user: self._close(recall, user=user))
            self.assertEqual(recall.state, "open")
        self._close(recall)
        self.assertEqual(recall.state, "closed")
        # Once closed, the right is refused first, the state then.
        for user in (self.clerk, self.controller, self.deputy, self.manager):
            error = self._refused(AccessError, lambda user=user: self._close(recall, user=user))
            self.assertIs(type(error), AccessError)
        error = self._refused(UserError, lambda: self._close(recall))
        self.assertIs(type(error), UserError)

    def test_a_closed_recall_does_not_change(self):
        """After the closure: a later return leaves its figures as closed; its unrecovered
        lines and costs are not added, changed nor deleted; no destruction is recorded; it
        is never deleted, nor is its alert."""
        recall = self._open(self._alert(lots=self.lot_f1))
        unrecovered = self._unrecovered(recall, 700, "Destroyed by the customers.")
        cost = self.env["qs.lot.recall.cost"].with_user(self.manager).create(
            {"recall_id": recall.id, "cost_type": "transport", "amount": 120.0}
        )
        self._close(recall)
        self._return(self.delivery_one, [(self.lot_f1, 100)], at(16))
        self.assertEqual(self._figures(recall), (700, 0, 0, 700, 0))
        with self.assertRaises(UserError):
            self._unrecovered(recall, 1, "Late.")
        with self.assertRaises(AccessError):
            unrecovered.with_user(self.manager).quantity = 600
        with self.assertRaises(AccessError):
            unrecovered.with_user(self.manager).unlink()
        with self.assertRaises(AccessError):
            cost.with_user(self.manager).amount = 10.0
        with self.assertRaises(UserError):
            self._destroy(recall, self.customer_3, 10)
        for user in (self.manager, self.executive):
            with self.assertRaises((AccessError, UserError)):
                recall.with_user(user).unlink()
        with self.assertRaises(UserError):
            recall.unlink()
        with self.assertRaises(UserError):
            recall.alert_id.unlink()

    def test_a_child_never_changes_its_recall(self):
        """An unrecovered line or a cost moved to another recall would escape the rule of
        that recall: the link is frozen, for everybody. A user without the right to write
        it is refused for his right first."""
        recall = self._open(self._alert(lots=self.lot_f1))
        other = self._open(self._alert(lots=self.lot_f2))
        unrecovered = self._unrecovered(recall, 10, "Consumed.")
        cost = self.env["qs.lot.recall.cost"].with_user(self.manager).create(
            {"recall_id": recall.id, "cost_type": "storage", "amount": 40.0}
        )
        for record, readers in (
            (unrecovered, (self.clerk, self.controller, self.deputy, self.executive)),
            (cost, (self.deputy, self.executive)),
        ):
            for user in readers:
                error = self._refused(
                    AccessError,
                    lambda record=record, user=user: record.with_user(user).write(
                        {"recall_id": other.id}
                    ),
                )
                self.assertIs(type(error), AccessError)
            for record_as in (record.with_user(self.manager), record.with_env(self.env)):
                error = self._refused(
                    UserError, lambda record_as=record_as: record_as.write({"recall_id": other.id})
                )
                self.assertIs(type(error), UserError)
            self.assertEqual(record.recall_id, recall)
        with self.assertRaises(ValidationError):
            self._unrecovered(recall, 10, "Not of this recall.", lot=self.lot_f2)

    def test_lots_and_figures_frozen_at_opening(self):
        """The recall keeps the lots and the dossier of its opening: a return before the
        opening is netted in the distributed quantity, never counted as returned; a lot
        added to the alert later goes to a new recall from it; a lot already in an open
        recall of the company is left out; without a lot left, no recall."""
        self._return(self.delivery_one, [(self.lot_f1, 20)], at(10, 30))
        alert = self._alert(lots=self.lot_f1)
        recall = self._open(alert)
        self.assertEqual(self._figures(recall)[:2], (680, 0))
        alert.with_user(self.manager).lot_ids = [Command.link(self.lot_f2.id)]
        self.assertEqual(recall.line_ids.lot_id, self.lot_f1)
        second = self._open(alert, when=at(11, 30))
        self.assertEqual(second.line_ids.lot_id, self.lot_f2)
        with self.assertRaises(UserError):
            self._open(alert, when=at(11, 40))
        other = self._alert(lots=self.lot_f1 | self.lot_1, when=at(11, 50))
        third = self._open(other, when=at(12))
        self.assertEqual(third.line_ids.lot_id, self.lot_1)
        with self.assertRaises(AccessError):
            recall.with_user(self.manager).alert_id = other
        with self.assertRaises(AccessError):
            self.env["qs.lot.recall"].with_user(self.manager).create(
                {"alert_id": other.id, "state": "closed"}
            )
        with self.assertRaises(AccessError):
            self.env["qs.lot.recall.line"].with_user(self.manager).create(
                {"recall_id": recall.id, "lot_id": self.lot_f2.id}
            )

    def test_the_lots_of_a_recall_never_change(self):
        """The closing reads the lines of the opening: nobody, the superuser included,
        removes a line or changes its lot, dossier or recall, so a recall with a gap never
        closes by being emptied."""
        recall = self._open(self._alert(lots=self.lot_f1))
        other = self._open(self._alert(lots=self.lot_f2))
        line = self._line(recall)
        for command in (Command.clear(), Command.delete(line.id), Command.unlink(line.id)):
            self._refused(
                AccessError, lambda command=command: recall.write({"line_ids": [command]})
            )
        for call in (
            lambda: line.unlink(),
            lambda: line.write({"dossier_id": self._line(other, self.lot_f2).dossier_id.id}),
            lambda: line.write({"lot_id": self.lot_f2.id}),
            lambda: line.write({"recall_id": other.id}),
        ):
            self._refused(UserError, call)
        self.env.invalidate_all()
        self.assertEqual(recall.line_ids, line)
        self.assertEqual(line.lot_id, self.lot_f1)
        self._refused(UserError, lambda: recall.write({"state": "closed"}))
        self.assertEqual(recall.state, "open")

    def test_the_opening_names_every_lot_left_out(self):
        """A lot of the alert left out of an opening because a recall of the same alert
        holds it, closed or not, is named in the journal with that recall."""
        alert = self._alert(lots=self.lot_f1)
        first = self._open(alert)
        self._unrecovered(first, 700, "Consumed.")
        self._close(first)
        alert.with_user(self.manager).lot_ids = [Command.link(self.lot_f2.id)]
        second = self._open(alert, when=at(16))
        self.assertEqual(second.line_ids.lot_id, self.lot_f2)
        self.assertTrue(
            any(
                "Left out" in message.body and f"F1 ({first.name})" in message.body
                for message in second.message_ids
            ),
            second.message_ids.mapped("body"),
        )

    def test_a_destruction_is_recorded_by_the_wizard_only(self):
        """A destruction counts the lot in its scrap move: only the wizard records one,
        after its checks; nobody, the superuser included, creates one otherwise, changes
        or deletes one."""
        recall = self._open(self._alert(lots=self.lot_f1))
        destruction = self._destroy(recall, self.customer_3, 10)
        delivery_move = self.delivery_three.move_ids[:1]
        self._refused(
            AccessError,
            lambda: self.env["qs.lot.recall.destruction"].create(
                {
                    "recall_id": recall.id,
                    "lot_id": self.lot_f1.id,
                    "partner_id": self.customer_3.id,
                    "move_id": delivery_move.id,
                    "date": at(13),
                    "user_id": self.env.uid,
                    "attestation": ATTESTATION,
                }
            ),
        )
        self._refused(UserError, lambda: destruction.write({"move_id": delivery_move.id}))
        self._refused(UserError, lambda: destruction.unlink())
        self.env.invalidate_all()
        self.assertEqual(recall.destruction_ids, destruction)
        self.assertEqual(destruction.move_id.location_dest_id.usage, "inventory")
        self.assertEqual(self._figures(recall)[2], 10)

    def test_the_opening_values_never_change(self):
        """The alert, reference, opening date and author of a recall are those of its
        opening: the superuser too writes its state only, which the closing checks."""
        alert = self._alert(lots=self.lot_f1)
        recall = self._open(alert)
        other = self._alert(lots=self.lot_f2, when=at(10, 30))
        for vals in (
            {"alert_id": other.id},
            {"date_open": at(9)},
            {"user_id": self.clerk.id},
            {"name": "RECALL/OTHER"},
            {"date_closed": at(12)},
        ):
            self._refused(AccessError, lambda vals=vals: recall.write(vals))
        self.env.invalidate_all()
        self.assertRecordValues(
            recall,
            [
                {
                    "alert_id": alert.id,
                    "date_open": at(11),
                    "user_id": self.manager.id,
                    "date_closed": False,
                }
            ],
        )
        self.assertTrue(recall.name.startswith("RECALL/"))

    def test_the_lines_are_written_by_the_opening_and_the_closing_only(self):
        """Nobody, the superuser included, adds a line to a recall or rewrites its figures;
        a line keeps the figures of its opening whatever its dossier becomes."""
        recall = self._open(self._alert(lots=self.lot_f1))
        other = self._open(self._alert(lots=self.lot_f2))
        line = self._line(recall)
        self._refused(
            AccessError,
            lambda: self.env["qs.lot.recall.line"].create(
                {
                    "recall_id": recall.id,
                    "lot_id": self.lot_1.id,
                    "dossier_id": self._line(other, self.lot_f2).dossier_id.id,
                }
            ),
        )
        for vals in (
            {"closed_qty_returned": 700},
            {"qty_distributed": 0},
            {"qty_initial": 0},
            {"qty_in_stock": 0},
        ):
            error = self._refused(UserError, lambda vals=vals: line.write(vals))
            self.assertIs(type(error), UserError)
            # Nobody has the right to write a line: a user is refused for it first.
            for user in (self.clerk, self.manager, self.executive):
                error = self._refused(
                    AccessError, lambda vals=vals, user=user: line.with_user(user).write(vals)
                )
                self.assertIs(type(error), AccessError)
        closing = line.with_context(**{RECALL_WRITE_KEY: RECALL_WRITE})
        self._refused(UserError, lambda: closing.write({"qty_distributed": 0}))
        line.dossier_id.write({"qty_delivered": 0, "date": at(18)})
        self._return(self.delivery_one, [(self.lot_f1, 300)], at(12))
        self.assertEqual(recall.line_ids, line)
        self.assertEqual(self._figures(recall), (700, 300, 0, 0, 400))

    def test_a_closed_recall_refuses_its_records_to_the_superuser_too(self):
        """Once closed, neither its unrecovered quantities, its costs nor its destructions
        are created, changed or deleted, by the superuser either. The refusal comes before
        the change: caught without a savepoint, it leaves nothing behind."""
        recall = self._open(self._alert(lots=self.lot_f1))
        destruction = self._destroy(recall, self.customer_3, 10)
        # As the superuser: the manager is refused by the access rights first.
        unrecovered = self._unrecovered(recall, 690, "Destroyed.").with_env(self.env)
        cost = self.env["qs.lot.recall.cost"].create(
            {"recall_id": recall.id, "cost_type": "transport", "amount": 120.0}
        )
        self._close(recall)
        for call in (
            lambda: unrecovered.write({"quantity": 600}),
            lambda: unrecovered.unlink(),
            lambda: cost.write({"amount": 10.0}),
            lambda: cost.unlink(),
            lambda: self._unrecovered(recall, 1, "Late.", user=self.env.user),
            lambda: self._unrecovered(recall, 2, "Late.", user=self.manager),
            lambda: self.env["qs.lot.recall.cost"].create(
                {"recall_id": recall.id, "cost_type": "other", "amount": 1.0}
            ),
            lambda: self.env["qs.lot.recall.cost"]
            .with_user(self.manager)
            .create({"recall_id": recall.id, "cost_type": "other", "amount": 2.0}),
            lambda: self.env["qs.lot.recall.destruction"]
            .with_context(**{RECALL_WRITE_KEY: RECALL_WRITE})
            .create(
                {
                    "recall_id": recall.id,
                    "lot_id": self.lot_f1.id,
                    "partner_id": self.customer_3.id,
                    "move_id": destruction.move_id.id,
                    "date": at(16),
                    "user_id": self.env.uid,
                    "attestation": ATTESTATION,
                }
            ),
        ):
            # The recall's own refusal, not an access error that a user would get anyway.
            error = self._refused(UserError, call)
            self.assertIs(type(error), UserError, error)
        self.env.invalidate_all()
        self.assertEqual(recall.unrecovered_ids, unrecovered)
        self.assertEqual(unrecovered.quantity, 690)
        self.assertEqual(recall.cost_ids, cost)
        self.assertEqual(cost.amount, 120.0)
        self.assertEqual(recall.destruction_ids, destruction)
        for model in ("qs.lot.recall.unrecovered", "qs.lot.recall.cost"):
            self.assertEqual(
                self.env[model].search_count([("recall_id", "=", recall.id)]), 1, model
            )

    def test_one_open_recall_per_lot_and_company_in_the_database(self):
        """Two openings racing on the same lot: the partial unique index refuses the
        second line, whatever passed the check of the opening."""
        recall = self._open(self._alert(lots=self.lot_f1))
        other = self._open(self._alert(lots=self.lot_f2))
        held = self._line(recall)
        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"):
            self.env["qs.lot.recall.line"].with_context(
                **{RECALL_WRITE_KEY: RECALL_WRITE}
            ).create(
                {
                    "recall_id": other.id,
                    "lot_id": self.lot_f1.id,
                    "dossier_id": held.dossier_id.id,
                    "dossier_date": held.dossier_date,
                }
            )
            self.env.flush_all()

    def test_every_change_of_its_records_updates_the_recall_row(self):
        """A closing and a change of an unrecovered quantity, a cost or a destruction
        running at the same time never both commit: each of these changes updates the
        recall's row, which the closing updates too, so the later to write fails under
        repeatable read. Here, the row's version (ctid) changes with each of them."""
        recall = self._open(self._alert(lots=self.lot_f1))

        def version():
            self.env.flush_all()
            self.env.cr.execute("SELECT ctid FROM qs_lot_recall WHERE id = %s", [recall.id])
            return self.env.cr.fetchone()[0]

        calls = (
            lambda: self._unrecovered(recall, 10, "Consumed."),
            lambda: recall.unrecovered_ids.with_user(self.manager).write({"quantity": 20}),
            lambda: recall.unrecovered_ids.with_user(self.manager).unlink(),
            lambda: self.env["qs.lot.recall.cost"].with_user(self.manager).create(
                {"recall_id": recall.id, "cost_type": "storage", "amount": 40.0}
            ),
            lambda: recall.cost_ids.with_user(self.manager).write({"amount": 50.0}),
            lambda: recall.cost_ids.with_user(self.manager).unlink(),
            lambda: self._destroy(recall, self.customer_3, 10),
        )
        for call in calls:
            before = version()
            call()
            self.assertNotEqual(version(), before)
        self.assertEqual(self._figures(recall)[1:4], (0, 10, 0))

    def test_destruction_checks(self):
        """A destruction names a customer of the lot's dossier, a quantity above zero and
        not above the gap, and its attestation; the manager records it."""
        recall = self._open(self._alert(lots=self.lot_f1))
        with self.assertRaises(UserError):
            self._destroy(recall, self.supplier_1, 10)
        with self.assertRaises(UserError):
            self._destroy(recall, self.customer_3, 701)
        with self.assertRaises(UserError):
            self._destroy(recall, self.customer_3, 0)
        with self.assertRaises(UserError):
            self._destroy(recall, self.customer_3, 10, attestation=False)
        for user in (self.clerk, self.controller, self.executive):
            with self.assertRaises(AccessError):
                self._destroy(recall, self.customer_3, 10, user=user)
        self.assertFalse(recall.destruction_ids)
        destruction = self._destroy(recall, self.address_1, 10)
        self.assertEqual(destruction.partner_id, self.address_1)
        self.assertEqual(self._figures(recall)[2], 10)
        with self.assertRaises(AccessError):
            destruction.with_user(self.manager).attestation = False
        with self.assertRaises(AccessError):
            destruction.with_user(self.manager).unlink()
        with self.assertRaises(AccessError):
            self.env["qs.lot.recall.destruction"].with_user(self.manager).create(
                {"recall_id": recall.id, "move_id": destruction.move_id.id}
            )

    def test_the_wizard_locks_the_recall_before_its_scrap_move(self):
        """The destruction wizard checks its recall open in the database and locks it before
        it writes anything: on a recall another transaction closed after this one read it
        open, the refusal, even caught without a savepoint, leaves no stock move behind."""
        recall = self._open(self._alert(lots=self.lot_f1))
        wizard = (
            self.env["qs.lot.recall.destroy"]
            .with_user(self.manager)
            .create(
                {
                    "recall_id": recall.id,
                    "line_id": self._line(recall).id,
                    "partner_id": self.customer_3.id,
                    "quantity": 50,
                    "attestation": ATTESTATION,
                    "attestation_name": "attestation.pdf",
                }
            )
        )
        self._closed_elsewhere(recall)
        moves = self.env["stock.move"].search_count([])
        error = self._refused(UserError, wizard.action_confirm)
        self.assertIs(type(error), UserError)
        self.assertEqual(self.env["stock.move"].search_count([]), moves)
        self.assertFalse(recall.destruction_ids)

    def test_the_closing_locks_the_recall_before_its_figures(self):
        """The closing checks its recall open in the database and locks it before it writes
        the figures of its lines: a recall another transaction closed after this one read it
        open is refused, even caught without a savepoint, its lines and journal untouched."""
        recall = self._open(self._alert(lots=self.lot_f1))
        self._unrecovered(recall, 700, "Consumed.")
        messages = len(recall.message_ids)
        self._closed_elsewhere(recall)
        error = self._refused(UserError, lambda: self._close(recall))
        self.assertIs(type(error), UserError)
        self.assertFalse(self._line(recall).closed_qty_unrecovered)
        self.assertFalse(recall.closed_by_id)
        self.assertEqual(len(recall.message_ids), messages)

    def test_a_line_is_written_on_an_open_recall_only(self):
        """Even with the module's marker, the superuser neither writes the figures of a line
        of a closed recall nor adds a line to it: the line's create and write check the
        recall open in the database and lock it first; refused, even caught without a
        savepoint, they leave nothing written."""
        recall = self._open(self._alert(lots=self.lot_f1)).with_env(self.env)
        self._unrecovered(recall, 700, "Consumed.")
        self._close(recall)
        line = self._line(recall)
        marker = {RECALL_WRITE_KEY: RECALL_WRITE}
        error = self._refused(
            UserError, lambda: line.with_context(**marker).write({"closed_qty_returned": 5})
        )
        self.assertIs(type(error), UserError)
        error = self._refused(
            UserError,
            lambda: self.env["qs.lot.recall.line"]
            .with_context(**marker)
            .create(
                {
                    "recall_id": recall.id,
                    "lot_id": self.lot_f2.id,
                    "dossier_id": line.dossier_id.id,
                    "dossier_date": line.dossier_date,
                }
            ),
        )
        self.assertIs(type(error), UserError)
        self.env.invalidate_all()
        self.assertEqual(line.closed_qty_returned, 0)
        self.assertEqual(recall.line_ids, line)

    def test_a_line_or_destruction_refused_before_the_recall_is_locked(self):
        """Even with the module's marker, a user who may not create a line or a destruction
        is refused on that right first: the recall is neither checked open nor locked."""
        recall = self._open(self._alert(lots=self.lot_f1))
        line = self._line(recall)
        destruction = self._destroy(recall, self.customer_3, 10)
        marker = {RECALL_WRITE_KEY: RECALL_WRITE}
        for model, vals in (
            (
                "qs.lot.recall.line",
                {
                    "recall_id": recall.id,
                    "lot_id": self.lot_f2.id,
                    "dossier_id": line.dossier_id.id,
                    "dossier_date": line.dossier_date,
                },
            ),
            (
                "qs.lot.recall.destruction",
                {"recall_id": recall.id, "move_id": destruction.move_id.id},
            ),
        ):
            Model = self.env[model].with_user(self.manager).with_context(**marker)
            with (
                patch.object(type(recall), "_qs_touch_open", autospec=True) as touch,
                self.assertRaises(AccessError),
            ):
                Model.create(vals)
            touch.assert_not_called()

    def test_the_state_is_written_alone(self):
        """A write of the state carries no other value: combined with a change of its
        unrecovered quantities or its costs, it is refused before anything is written, even
        for the superuser whose error is caught without a savepoint."""
        recall = self._open(self._alert(lots=self.lot_f1)).with_env(self.env)
        unrecovered = self._unrecovered(recall, 700, "Consumed.")
        for vals in (
            {"unrecovered_ids": [Command.update(unrecovered.id, {"quantity": 699})]},
            {"cost_ids": [Command.create({"cost_type": "transport", "amount": 1.0})]},
        ):
            error = self._refused(
                UserError, lambda vals=vals: recall.write({"state": "closed", **vals})
            )
            self.assertIs(type(error), UserError)
            self.env.invalidate_all()
            self.assertRecordValues(
                recall, [{"state": "open", "date_closed": False, "closed_by_id": False}]
            )
            self.assertFalse(recall.line_ids.closed_qty_unrecovered)
            self.assertEqual(unrecovered.quantity, 700)
            self.assertFalse(recall.cost_ids)
        recall.write({"state": "closed"})
        self.assertEqual(recall.state, "closed")

    @mute_logger("odoo.sql_db")
    def test_what_a_closed_recall_points_to_is_not_deleted(self):
        """Deleting what the records of a closed recall point to would change them without
        their guards (an optional link emptied): every link of the recall and of its records
        is restricted, or follows the recall, which is never deleted."""
        partner = self.env["res.partner"].create({"name": "Grocer Four"})
        recall = self._open(self._alert(lots=self.lot_f1))
        unrecovered = self._unrecovered(recall, 700, "Consumed.", partner_id=partner.id)
        self._close(recall)
        with self.assertRaises(IntegrityError):
            partner.unlink()
        self.env.invalidate_all()
        self.assertEqual(unrecovered.partner_id, partner)
        for model in (
            "qs.lot.recall",
            "qs.lot.recall.line",
            "qs.lot.recall.unrecovered",
            "qs.lot.recall.cost",
            "qs.lot.recall.destruction",
        ):
            # Odoo's own log of the author of the row and of its last write aside.
            for field in self.env[model]._fields.values():
                if field.type == "many2one" and field.store and not field.related:
                    if field.name not in ("create_uid", "write_uid"):
                        self.assertIn(field.ondelete, ("restrict", "cascade"), field)

    def test_the_attestation_is_removed_by_nobody(self):
        """The attestation of a destruction of a closed recall is not lost through an
        attachment, even deleted by the superuser: only the destruction's write could change
        it, and it refuses the superuser too."""
        recall = self._open(self._alert(lots=self.lot_f1))
        destruction = self._destroy(recall, self.customer_3, 150)
        self._unrecovered(recall, 550, "Consumed.")
        self._close(recall)
        self.env["ir.attachment"].search(
            [
                ("res_model", "=", "qs.lot.recall.destruction"),
                ("res_id", "=", destruction.id),
                ("res_field", "=", "attestation"),
            ]
        ).unlink()
        self.env.invalidate_all()
        self.assertTrue(destruction.attestation)
        error = self._refused(UserError, lambda: destruction.write({"attestation": False}))
        self.assertIs(type(error), UserError)
        self.env.invalidate_all()
        self.assertTrue(destruction.attestation)
        self.assertEqual(destruction.quantity, 150)

    def test_notification_values_of_the_open_recalls(self):
        """The hook a localization fills is a recordset method: a notification prepared
        from the alert calls it once, on all the alert's open recalls, so that the
        localization combines their content, even when there is none; none here."""
        Recall = self.env["qs.lot.recall"]
        alert = self._alert(lots=self.lot_f1)
        calls = []

        def combined(recalls):
            calls.append(recalls)
            return {
                "risk_description": " ".join(
                    f"Recall {recall.name} opened." for recall in recalls.sorted("id")
                )
            }

        def hook():
            return patch.object(type(Recall), "_qs_notification_values", combined)

        with hook():
            self.env["qs.lot.recall.notification"]._qs_prefill_values(alert)
        self.assertEqual(calls, [Recall])
        first = self._open(alert)
        alert.with_user(self.manager).lot_ids = [Command.link(self.lot_f2.id)]
        second = self._open(alert, when=at(11, 30))
        self.assertEqual((first | second)._qs_notification_values(), {})
        calls.clear()
        with hook(), freeze_time(at(11, 40)):
            action = alert.with_user(self.deputy).action_notify()
        notification = self.env["qs.lot.recall.notification"].browse(action["res_id"])
        self.assertEqual(calls, [first | second])
        self.assertEqual(
            notification.risk_description,
            f"Recall {first.name} opened. Recall {second.name} opened.",
        )

    def test_opening_needs_the_manager(self):
        """§ 4.2: only Recalls: Manager opens a recall."""
        alert = self._alert(lots=self.lot_f1)
        for user in (self.clerk, self.controller, self.deputy, self.executive):
            with self.assertRaises(AccessError):
                self._open(alert, user=user)
        self.assertFalse(alert.recall_ids)
        self.assertEqual(self.lot_f1.qs_hold_state, "available")
        with freeze_time(at(11)):
            recall = self._open(alert)
        self.assertEqual(alert.recall_ids, recall)
        self.assertEqual(recall.user_id, self.manager)
        self.assertEqual(recall.company_id, self.company_a)
        self.assertTrue(recall.name.startswith("RECALL/"))
