# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un utilisateur ne voit les plans de réorganisation, et leurs lignes, que des
sociétés qui lui sont permises."""
from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged


@tagged("-at_install", "post_install")
class TestWmsReorgPlanCompanyIsolation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B réorganisation"})
        category = cls.env.ref(
            "wms_onssa_ma.cat_pec_congeles", raise_if_not_found=False
        ) or cls.env["wms.zone.category"].create(
            {"name": "Catégorie isolation", "code": "ISOLATION_REORG"}
        )
        owner = cls.env["res.partner"].create({"name": "Client réorganisation"})
        product = cls.env["product.product"].create(
            {
                "name": "Article réorganisation",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.plans = {}
        for company in (cls.company_a, cls.company_b):
            pallet = cls.env["wms.pallet"].create(
                {
                    "owner_id": owner.id,
                    "product_id": product.id,
                    "sanitary_category_id": category.id,
                    "dimension_id": dimension.id,
                    "company_id": company.id,
                }
            )
            stock = cls.env["stock.warehouse"].search(
                [("company_id", "=", company.id)], limit=1
            ).lot_stock_id
            cls.plans[company] = cls.env["wms.reorg.plan"].create(
                {
                    "plan_type": "daily",
                    "company_id": company.id,
                    "line_ids": [
                        Command.create(
                            {
                                "pallet_id": pallet.id,
                                "source_location_id": stock.id,
                                "reason": "Isolation",
                            }
                        )
                    ],
                }
            )
        cls.plan_a = cls.plans[cls.company_a]
        cls.plan_b = cls.plans[cls.company_b]
        cls.manager_a = new_test_user(
            cls.env,
            login="reorg_isolation_a",
            groups="base.group_user,stock.group_stock_manager",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )
        # Holds create, not write, on plans and lines (security/ir.access.csv).
        cls.user_a = new_test_user(
            cls.env,
            login="reorg_create_guard_a",
            groups="base.group_user,stock.group_stock_user",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )

    def test_fixture_has_a_plan_in_each_company(self):
        self.assertEqual(self.plan_b.company_id, self.company_b)
        self.assertEqual(self.plan_b.line_ids.company_id, self.company_b)

    def test_plans_of_another_company_are_out_of_reach(self):
        Plan = self.env["wms.reorg.plan"].with_user(self.manager_a)
        both = self.plan_a | self.plan_b
        self.assertEqual(Plan.search([("id", "in", both.ids)]), self.plan_a)
        with self.assertRaises(AccessError):
            self.plan_b.with_user(self.manager_a).read(["name"])
        with self.assertRaises(AccessError):
            self.plan_b.with_user(self.manager_a).action_accept()
        self.assertEqual(self.plan_b.state, "proposed")

    def test_plan_lines_of_another_company_are_out_of_reach(self):
        Line = self.env["wms.reorg.plan.line"].with_user(self.manager_a)
        lines = self.plan_a.line_ids | self.plan_b.line_ids
        self.assertEqual(Line.search([("id", "in", lines.ids)]), self.plan_a.line_ids)
        with self.assertRaises(AccessError):
            self.plan_b.line_ids.with_user(self.manager_a).read(["reason"])

    def test_locations_of_another_company_are_refused(self):
        """Un plan de la société A ne relie ni chambre ni emplacement de la société B."""
        stock_b = self.plan_b.line_ids.source_location_id
        self.assertEqual(stock_b.company_id, self.company_b)
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.plan_a.write({"room_id": stock_b.id})
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.plan_a.line_ids.write({"source_location_id": stock_b.id})
        # La destination est déjà tenue dans l'entrepôt de la palette.
        with self.assertRaises(UserError):
            self.plan_a.line_ids.write({"dest_location_id": stock_b.id})

    def test_a_line_cites_only_a_pallet_of_its_company(self):
        """Une ligne du plan de A ne déplace pas une palette de B."""
        pallet_b = self.plan_b.line_ids.pallet_id
        self.assertEqual(pallet_b.company_id, self.company_b)
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.plan_a.line_ids.write({"pallet_id": pallet_b.id})

    def test_lines_follow_the_company_of_their_plan(self):
        """Une ligne ne garde pas un emplacement de la société A quand son plan,
        ou la ligne elle-même, passe dans la société B."""
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.plan_a.write({"company_id": self.company_b.id})
        # A line never changes plan, whatever the company (refused before
        # the company check can see it).
        with self.assertRaisesRegex(ValidationError, "reste dans le plan"):
            self.plan_a.line_ids.write({"plan_id": self.plan_b.id})

    def _foreign_move(self):
        """A stock move of the company, alien to any plan."""
        line = self.plan_a.line_ids
        return self.env["stock.move"].create(
            {
                "product_id": line.pallet_id.product_id.id,
                "product_uom_qty": 1.0,
                "uom_id": line.pallet_id.product_id.uom_id.id,
                "location_id": line.source_location_id.id,
                "location_dest_id": line.source_location_id.id,
                "company_id": self.company_a.id,
            }
        )

    def _line_vals(self, **extra):
        line = self.plan_a.line_ids
        return {
            "pallet_id": line.pallet_id.id,
            "source_location_id": line.source_location_id.id,
            "reason": "Création",
            **extra,
        }

    def test_plan_is_born_proposed_by_values(self):
        """I3: the create values do not give a plan another state."""
        plan = self.env["wms.reorg.plan"].with_user(self.user_a).create(
            {"plan_type": "daily", "state": "accepted"}
        )
        self.assertEqual(plan.state, "proposed")

    def test_plan_is_born_proposed_by_context(self):
        """I3: a ``default_state`` context key does not either."""
        plan = (
            self.env["wms.reorg.plan"]
            .with_user(self.user_a)
            .with_context(default_state="accepted")
            .create({"plan_type": "daily"})
        )
        self.assertEqual(plan.state, "proposed")

    def test_plan_line_is_born_without_move_by_values(self):
        """I4: a line, alone or through its plan, does not name a move."""
        move = self._foreign_move()
        with self.assertRaises(ValidationError):
            self.env["wms.reorg.plan.line"].with_user(self.user_a).create(
                self._line_vals(plan_id=self.plan_a.id, move_id=move.id)
            )
        with self.assertRaises(ValidationError):
            self.env["wms.reorg.plan"].with_user(self.user_a).create(
                {
                    "plan_type": "daily",
                    "line_ids": [Command.create(self._line_vals(move_id=move.id))],
                }
            )

    def test_plan_line_is_born_without_move_by_context(self):
        """I4: a ``default_move_id`` context key is ignored, alone or through
        the plan."""
        move = self._foreign_move()
        line = (
            self.env["wms.reorg.plan.line"]
            .with_user(self.user_a)
            .with_context(default_move_id=move.id)
            .create(self._line_vals(plan_id=self.plan_a.id))
        )
        self.assertFalse(line.move_id)
        plan = (
            self.env["wms.reorg.plan"]
            .with_user(self.user_a)
            .with_context(default_move_id=move.id)
            .create({"plan_type": "daily", "line_ids": [Command.create(self._line_vals())]})
        )
        self.assertTrue(plan.line_ids)
        self.assertFalse(plan.line_ids.move_id)

    def test_plan_line_is_born_without_move_by_user_default(self):
        """I4: a personal default (``ir.default``), which any internal user may
        set for himself, does not give a line a move, alone or through the plan."""
        move = self._foreign_move()
        self.env["ir.default"].with_user(self.user_a).set(
            "wms.reorg.plan.line", "move_id", move.id, user_id=True
        )
        line = (
            self.env["wms.reorg.plan.line"]
            .with_user(self.user_a)
            .create(self._line_vals(plan_id=self.plan_a.id))
        )
        self.assertFalse(line.move_id)
        plan = (
            self.env["wms.reorg.plan"]
            .with_user(self.user_a)
            .create({"plan_type": "daily", "line_ids": [Command.create(self._line_vals())]})
        )
        self.assertTrue(plan.line_ids)
        self.assertFalse(plan.line_ids.move_id)

    def test_own_plan_still_moves_forward(self):
        self.plan_a.with_user(self.manager_a).action_accept()
        self.assertEqual(self.plan_a.state, "accepted")
