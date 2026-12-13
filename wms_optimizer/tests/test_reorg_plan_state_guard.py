# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""L'état d'un plan de réorganisation ne change que par ses actions, et celui
d'une ligne suit sa destination et son transfert : ni une écriture directe, ni
une valeur par défaut, ni une commande de ligne ne les posent."""
from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged

from ..models.wms_reorg_plan import _STATE_GRANT

PLAN_STATES = ("proposed", "accepted", "in_progress", "done", "cancelled")
LINE_STATES = ("unresolved", "proposed", "in_progress", "done", "cancelled")


@tagged("-at_install", "post_install")
class TestWmsReorgPlanStateGuard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        category = cls.env["wms.zone.category"].create(
            {"name": "Catégorie garde d'état", "code": "STATE_GUARD_REORG"}
        )
        owner = cls.env["res.partner"].create({"name": "Client garde d'état"})
        product = cls.env["product.product"].create(
            {
                "name": "Article garde d'état",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "sanitary_category_id": category.id,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "company_id": cls.env.company.id,
            }
        )
        cls.stock = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        ).lot_stock_id
        # Holds create, write and unlink on plans and lines.
        cls.manager = new_test_user(
            cls.env,
            login="reorg_state_guard_manager",
            groups="base.group_user,stock.group_stock_manager",
        )
        cls.Plan = cls.env["wms.reorg.plan"].with_user(cls.manager)
        cls.Line = cls.env["wms.reorg.plan.line"].with_user(cls.manager)

    def _line_vals(self, **extra):
        return {
            "pallet_id": self.pallet.id,
            "source_location_id": self.stock.id,
            "reason": "Garde d'état",
            **extra,
        }

    def _plan(self, **extra):
        return self.Plan.create(
            {
                "plan_type": "daily",
                "line_ids": [Command.create(self._line_vals())],
                **extra,
            }
        )

    # -- Plan: writing ------------------------------------------------

    def test_plan_state_is_not_written_directly(self):
        plan = self._plan()
        for state in PLAN_STATES:
            with self.subTest(state=state), self.assertRaises(UserError):
                plan.write({"state": state})
            with self.subTest(state=state, sudo=True), self.assertRaises(UserError):
                plan.sudo().write({"state": state})
        self.assertEqual(plan.state, "proposed")

    def test_plan_actions_move_the_state(self):
        plan = self._plan()
        plan.action_accept()
        self.assertEqual(plan.state, "accepted")
        plan.action_cancel()
        self.assertEqual(plan.state, "cancelled")

    def test_the_actions_grant_serves_one_write_only(self):
        """Consumed by the action's own write: what runs after it (an automated
        action, a later call in the same transaction) has none left."""
        plan = self._plan()
        plan.action_accept()
        with self.assertRaises(UserError):
            plan.write({"state": "done"})
        with self.assertRaises(UserError):
            plan.sudo().write({"state": "accepted"})
        self.assertEqual(plan.state, "accepted")

    def test_a_grant_covers_only_its_own_records_and_state(self):
        plan, other = self._plan(), self._plan()
        cache = self.env.cr.cache
        # The grant names this plan and this state: a write that widens
        # either does not match it, and consumes it all the same.
        cache[_STATE_GRANT] = (frozenset(plan.ids), "accepted")
        with self.assertRaises(UserError):
            (plan | other).write({"state": "accepted"})
        self.assertNotIn(_STATE_GRANT, cache)
        cache[_STATE_GRANT] = (frozenset(plan.ids), "accepted")
        with self.assertRaises(UserError):
            plan.write({"state": "done"})
        self.assertNotIn(_STATE_GRANT, cache)
        self.assertEqual((plan | other).mapped("state"), ["proposed", "proposed"])

    # -- Plan: creation -----------------------------------------------

    def test_plan_is_born_proposed_whatever_the_defaults(self):
        self.assertEqual(self._plan(state="done").state, "proposed")
        self.assertEqual(
            self.Plan.with_context(default_state="done")
            .create({"plan_type": "daily"})
            .state,
            "proposed",
        )
        self.assertEqual(
            self.Plan.sudo()
            .with_context(default_state="done")
            .create({"plan_type": "daily"})
            .state,
            "proposed",
        )
        self.env["ir.default"].set(
            "wms.reorg.plan", "state", "done", user_id=self.manager.id
        )
        self.assertEqual(self.Plan.create({"plan_type": "daily"}).state, "proposed")

    def test_plan_copy_is_born_proposed(self):
        plan = self._plan()
        plan.action_accept()
        self.assertEqual(
            plan.with_context(default_state="done").copy().state, "proposed"
        )

    # -- Plan: deletion -----------------------------------------------

    def test_an_engaged_plan_is_not_deleted(self):
        plan = self._plan()
        plan.action_accept()
        with self.assertRaises(UserError):
            plan.unlink()
        with self.assertRaises(UserError):
            plan.sudo().unlink()
        self.assertTrue(plan.exists())

    def test_a_proposed_or_cancelled_plan_is_deleted(self):
        proposed, cancelled = self._plan(), self._plan()
        cancelled.action_cancel()
        (proposed | cancelled).unlink()
        self.assertFalse((proposed | cancelled).exists())

    # -- Lines --------------------------------------------------------

    def test_line_state_is_not_written(self):
        plan = self._plan()
        line = plan.line_ids
        for state in LINE_STATES:
            with self.subTest(state=state), self.assertRaises(ValidationError):
                line.write({"state": state})
            with self.subTest(state=state, sudo=True), self.assertRaises(
                ValidationError
            ):
                line.sudo().write({"state": state})
            with self.subTest(state=state, command=True), self.assertRaises(
                ValidationError
            ):
                plan.write({"line_ids": [Command.update(line.id, {"state": state})]})
        self.assertEqual(line.state, "unresolved")

    def test_line_is_not_born_in_another_state(self):
        plan = self._plan()
        with self.assertRaises(ValidationError):
            self.Line.create(self._line_vals(plan_id=plan.id, state="done"))
        with self.assertRaises(ValidationError):
            self._plan(line_ids=[Command.create(self._line_vals(state="done"))])

    def test_line_defaults_do_not_set_its_state(self):
        """A default never sticks: the line keeps its computed state."""
        plan = self._plan()
        by_context = self.Line.with_context(default_state="done").create(
            self._line_vals(plan_id=plan.id)
        )
        through_plan = (
            self.Plan.with_context(default_state="done")
            .create(
                {
                    "plan_type": "daily",
                    "line_ids": [Command.create(self._line_vals())],
                }
            )
            .line_ids
        )
        self.env["ir.default"].set(
            "wms.reorg.plan.line", "state", "done", user_id=self.manager.id
        )
        by_ir_default = self.Line.create(self._line_vals(plan_id=plan.id))
        for line in by_context | through_plan | by_ir_default:
            with self.subTest(line=line.id):
                self.assertEqual(line.state, line._wms_computed_state())
                self.assertEqual(line.state, "unresolved")

    def test_a_line_never_moves_to_another_plan(self):
        plan, other = self._plan(), self._plan()
        line = plan.line_ids
        with self.assertRaises(ValidationError):
            line.write({"plan_id": other.id})
        with self.assertRaises(ValidationError):
            other.write({"line_ids": [Command.link(line.id)]})
        with self.assertRaises(ValidationError):
            other.write({"line_ids": [Command.set(line.ids)]})
        with self.assertRaises(ValidationError):
            self.Plan.create(
                {"plan_type": "daily", "line_ids": [Command.link(line.id)]}
            )
        self.assertEqual(line.plan_id, plan)
        # Writing its own plan again is no move.
        line.write({"plan_id": plan.id})

    def test_line_is_born_in_its_computed_state(self):
        plan = self._plan()
        self.assertEqual(plan.line_ids.state, "unresolved")
