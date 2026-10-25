# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un utilisateur ne voit les plans de réorganisation, et leurs lignes, que des
sociétés qui lui sont permises."""
from odoo import Command
from odoo.exceptions import AccessError, UserError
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
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.plan_a.line_ids.write({"plan_id": self.plan_b.id})

    def test_own_plan_still_moves_forward(self):
        self.plan_a.with_user(self.manager_a).action_accept()
        self.assertEqual(self.plan_a.state, "accepted")
