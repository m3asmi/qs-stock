# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import freeze_time, new_test_user, tagged

from .common import at
from .common_alert import EXECUTIVE, MANAGER
from .common_recall import ATTESTATION, LotRecallCaseCommon


@tagged("post_install", "-at_install")
class TestLotRecallRights(LotRecallCaseCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.alert = cls.env["qs.lot.recall.alert"].create(
            {"lot_ids": [Command.set(cls.lot_f1.ids)], "risk_description": "Glass."}
        )
        cls.recall = cls.env["qs.lot.recall"].with_user(cls.manager).create(
            {"alert_id": cls.alert.id}
        )
        cls.cost = cls.env["qs.lot.recall.cost"].with_user(cls.manager).create(
            {
                "recall_id": cls.recall.id,
                "cost_type": "transport",
                "description": "Pick-up of the returns.",
                "amount": 1200.0,
            }
        )
        cls.unrecovered = cls.env["qs.lot.recall.unrecovered"].with_user(cls.manager).create(
            {
                "recall_id": cls.recall.id,
                "lot_id": cls.lot_f1.id,
                "quantity": 5,
                "justification": "Eaten.",
            }
        )

    def test_a_storekeeper_does_not_read_the_costs(self):
        """CM-13, MA-3, § 4.2: the costs of a recall are read by the recall groups only;
        the storekeeper and the quality controller read the recall, not its costs."""
        Cost = self.env["qs.lot.recall.cost"]
        for user in (self.clerk, self.controller):
            recall = self.recall.with_user(user)
            self.assertEqual(recall.read(["state"])[0]["state"], "open")
            for field in ("cost_total", "cost_ids"):
                with self.assertRaises(AccessError):
                    recall.read([field])
            with self.assertRaises(AccessError):
                Cost.with_user(user).search([])
            with self.assertRaises(AccessError):
                self.cost.with_user(user).read(["amount"])
        for user in (self.deputy, self.manager, self.executive):
            recall = self.recall.with_user(user)
            self.assertEqual(recall.read(["cost_total"])[0]["cost_total"], 1200.0)
            self.assertEqual(Cost.with_user(user).search([]), self.cost)
        for user in (self.deputy, self.executive):
            with self.assertRaises(AccessError):
                self.cost.with_user(user).amount = 1.0
        self.cost.with_user(self.manager).amount = 1300.0
        self.assertEqual(self.recall.cost_total, 1300.0)
        self.assertNotIn("1300", "".join(self.recall.message_ids.mapped("body")))

    def test_who_reads_and_who_conducts(self):
        """§ 4.2: the storekeeper, the controller, the deputy and the executive read the
        recall, its lines, destructions and unrecovered lines; only the manager records
        an unrecovered quantity."""
        for user in (self.clerk, self.controller, self.deputy, self.executive):
            recall = self.recall.with_user(user)
            recall.read(["name", "state", "alert_id", "date_open", "same_risk_lot_ids"])
            recall.line_ids.read(["qty_distributed", "qty_returned", "qty_gap"])
            recall.unrecovered_ids.read(["quantity", "justification"])
            recall.destruction_ids.read(["quantity"])
            with self.assertRaises(AccessError):
                self.env["qs.lot.recall.unrecovered"].with_user(user).create(
                    {
                        "recall_id": self.recall.id,
                        "lot_id": self.lot_f1.id,
                        "quantity": 1,
                        "justification": "Eaten.",
                    }
                )
            with self.assertRaises(AccessError):
                self.unrecovered.with_user(user).quantity = 1

    def test_another_company_does_not_see_the_recall(self):
        """Company restriction on every recall model."""
        company_b = self.env["res.company"].create({"name": "QS Recall B"})
        manager_b = new_test_user(
            self.env,
            login="qs_recall_manager_b",
            groups=MANAGER,
            company_id=company_b.id,
            company_ids=[Command.set(company_b.ids)],
        )
        for model in (
            "qs.lot.recall",
            "qs.lot.recall.line",
            "qs.lot.recall.unrecovered",
            "qs.lot.recall.cost",
            "qs.lot.recall.destruction",
        ):
            self.assertFalse(self.env[model].with_user(manager_b).search([]), model)
        with self.assertRaises(AccessError):
            self.recall.with_user(manager_b).read(["name"])

    def test_an_executive_of_another_company_does_not_close(self):
        """An executive of another company closing a recall of company A is refused for his
        right (AccessError) before its state and its figures are checked: its figures are
        not told to him, nothing of the closing is written."""
        company_b = self.env["res.company"].create({"name": "QS Recall Closing B"})
        executive_b = new_test_user(
            self.env,
            login="qs_recall_executive_b",
            groups=EXECUTIVE,
            company_id=company_b.id,
            company_ids=[Command.set(company_b.ids)],
        )
        recall = self.recall.with_user(executive_b)
        # With a gap, then without one.
        for quantity in (0, 695):
            if quantity:
                self._unrecovered(self.recall, quantity, "Destroyed by the customers.")
            error = self._refused(AccessError, recall.action_close)
            self.assertIs(type(error), AccessError)
            self.env.invalidate_all()
            self.assertEqual(self.recall.state, "open")
            self.assertFalse(self.recall.line_ids.closed_qty_unrecovered)
        self.recall.with_user(self.executive).action_close()
        self.assertEqual(self.recall.state, "closed")

    def test_another_company_is_refused_before_the_recall_state(self):
        """A manager of another company adding an unrecovered quantity or a cost to a
        recall of company A, closed or open, is refused for his right (AccessError), before
        the recall's state is read: nothing is written, the recall's row is not updated."""
        company_b = self.env["res.company"].create({"name": "QS Recall Refusal B"})
        manager_b = new_test_user(
            self.env,
            login="qs_recall_refusal_manager_b",
            groups=MANAGER,
            company_id=company_b.id,
            company_ids=[Command.set(company_b.ids)],
        )
        opened = self._open(self._alert(lots=self.lot_f2))
        self._unrecovered(self.recall, 695, "Destroyed by the customers.")
        self._close(self.recall)
        self.assertEqual(self.recall.state, "closed")

        def version(recall):
            self.env.flush_all()
            self.env.cr.execute("SELECT ctid FROM qs_lot_recall WHERE id = %s", [recall.id])
            return self.env.cr.fetchone()[0]

        for recall, lot in ((self.recall, self.lot_f1), (opened, self.lot_f2)):
            for model, vals in (
                (
                    "qs.lot.recall.unrecovered",
                    {"lot_id": lot.id, "quantity": 1, "justification": "Eaten."},
                ),
                ("qs.lot.recall.cost", {"cost_type": "transport", "amount": 1.0}),
            ):
                before = version(recall)
                count = self.env[model].search_count([])
                Model = self.env[model].with_user(manager_b)
                error = self._refused(
                    AccessError,
                    lambda Model=Model, recall=recall, vals=vals: Model.create(
                        {"recall_id": recall.id, **vals}
                    ),
                )
                self.assertIs(type(error), AccessError)
                self.assertEqual(version(recall), before, (recall.state, model))
                self.assertEqual(self.env[model].search_count([]), count, (recall.state, model))

    def test_the_destruction_wizard_stays_in_its_company(self):
        """The wizard holds an attestation: once the manager works in another company only,
        he no longer reads it, nor does a manager of that company."""
        company_b = self.env["res.company"].create({"name": "QS Recall Wizard B"})
        self.manager.company_ids = [Command.link(company_b.id)]
        manager_b = new_test_user(
            self.env,
            login="qs_recall_wizard_manager_b",
            groups=MANAGER,
            company_id=company_b.id,
            company_ids=[Command.set(company_b.ids)],
        )
        Wizard = self.env["qs.lot.recall.destroy"].with_user(self.manager)
        wizard = Wizard.with_context(allowed_company_ids=self.recall.company_id.ids).create(
            {
                "recall_id": self.recall.id,
                "line_id": self.recall.line_ids.id,
                "partner_id": self.customer_3.id,
                "quantity": 1,
                "attestation": ATTESTATION,
            }
        )
        self.assertEqual(wizard.company_id, self.recall.company_id)
        in_b = Wizard.with_context(allowed_company_ids=company_b.ids)
        self.assertFalse(in_b.search([("id", "=", wizard.id)]))
        with self.assertRaises(AccessError):
            in_b.browse(wizard.id).read(["attestation"])
        self.assertFalse(
            self.env["qs.lot.recall.destroy"].with_user(manager_b).search([("id", "=", wizard.id)])
        )

    def _done_move_in(self, env, lot, quantity, source, dest):
        """A done move of `lot` in the company of `env`, as common._done_move does."""
        move = env["stock.move"].create(
            {
                "product_id": lot.product_id.id,
                "uom_id": lot.product_id.uom_id.id,
                "product_uom_qty": quantity,
                "location_id": source.id,
                "location_dest_id": dest.id,
            }
        )
        move._action_confirm()
        move.move_line_ids.unlink()
        env["stock.move.line"].create(
            {
                "move_id": move.id,
                "product_id": lot.product_id.id,
                "uom_id": lot.product_id.uom_id.id,
                "lot_id": lot.id,
                "quantity": quantity,
                "location_id": source.id,
                "location_dest_id": dest.id,
            }
        )
        move.picked = True
        move._action_done()
        return move.move_line_ids

    def test_the_same_risk_stays_in_the_recall_company(self):
        """The flour lot M1, shared by the companies, also made bread in company B: that
        bread lot is not at the same risk for the recall of company A, read by its manager,
        by the superuser or in sudo (the walk searches the companies of its context)."""
        company_b = self.env["res.company"].create({"name": "QS Recall Same Risk B"})
        env_b = self.env(context=dict(self.env.context, allowed_company_ids=company_b.ids))
        stock_b = (
            env_b["stock.warehouse"]
            .search([("company_id", "=", company_b.id)], limit=1)
            .lot_stock_id
        )
        production_b = self.bread.with_company(company_b).property_stock_production
        self._receive(self.lot_m1, 100, self.supplier_1, at(7, 30), env=env_b)
        lot_b = self._lot("FB", self.bread)
        with freeze_time(at(8, 45)):
            consumed = self._done_move_in(env_b, self.lot_m1, 50, stock_b, production_b)
            produced = self._done_move_in(env_b, lot_b, 100, production_b, stock_b)
        produced.consume_line_ids = [Command.set(consumed.ids)]
        self.assertEqual(produced.company_id, company_b)
        # Walked in company B, the flour lot did make it.
        self.assertIn(lot_b, self.lot_m1.with_env(env_b)._qs_recall_walk()[1].lot_id)
        for recall in (self.recall, self.recall.with_env(self.env), self.recall.sudo()):
            self.env.invalidate_all()
            self.assertIn(self.lot_f2, recall.same_risk_lot_ids)
            self.assertNotIn(lot_b, recall.same_risk_lot_ids)

    def test_the_opening_is_in_the_journal(self):
        """The dated journal of the recall (CM-13): its opening, by its author, names the
        lots recalled and blocked."""
        self.assertEqual(self.recall.user_id, self.manager)
        self.assertTrue(self.recall.date_open)
        opening = self.recall.message_ids.filtered(lambda message: "F1" in (message.body or ""))
        self.assertEqual(opening.author_id, self.manager.partner_id)
