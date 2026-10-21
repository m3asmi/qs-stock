# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Les crons de réorganisation proposent un plan à chaque société.

Une tâche planifiée tourne sous OdooBot, sans sociétés autorisées :
``env.company`` y est sa société principale. Les deux crons ne regardaient
qu'elle ; une autre société n'avait jamais de plan.
"""
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, tagged


def run_as_cron(env, xmlid):
    """Comme le planificateur : l'utilisateur de la tâche, sans contexte."""
    cron = env.ref(xmlid)
    cron_env = env(user=cron.user_id.id, context={})
    return cron_env["ir.actions.server"].browse(cron.ir_actions_server_id.id).run()


@tagged("-at_install", "post_install")
class TestReorgCronsPerCompany(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_b = cls.env["res.company"].create({"name": "Réorganisation société B"})
        cls.env.user.company_ids = [Command.link(cls.company_b.id)]
        cls.category = cls.env.ref(
            "wms_onssa_ma.cat_pec_congeles", raise_if_not_found=False
        ) or cls.env["wms.zone.category"].create(
            {"name": "Produits de la pêche congelés", "code": "PEC_CONGELES"}
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.storage_category = cls.env["stock.storage.category"].create(
            {"name": "Bac unitaire sociétés", "allow_new_product": "empty"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Poisson congelé sociétés",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client dispersé société B"})
        cls._layout(cls.company_b)

    @classmethod
    def _layout(cls, company):
        """Une chambre de B, deux rayons de dix bacs : 2 palettes d'un côté,
        5 de l'autre, au même client."""
        Location = cls.env["stock.location"].with_company(company)
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        chamber = Location.create(
            {
                "name": "Chambre B (test)",
                "usage": "internal",
                "location_id": warehouse.lot_stock_id.id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "SOC-B",
                "wms_chamber_type": "storage",
                "wms_wall_position": 998,
                "wms_zone_category_id": cls.category.id,
                "company_id": company.id,
            }
        )
        for name, occupied in (("B-R1", 2), ("B-R2", 5)):
            zone = Location.create(
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": chamber.id,
                    "is_zone": True,
                    "company_id": company.id,
                }
            )
            bins = Location.create(
                [
                    {
                        "name": f"{name}-P{i:04d}",
                        "usage": "internal",
                        "location_id": zone.id,
                        "wms_depth_position": i,
                        "storage_category_id": cls.storage_category.id,
                        "company_id": company.id,
                    }
                    for i in range(1, 11)
                ]
            )
            for bin_location in bins[:occupied]:
                cls._occupy(company, bin_location)
        cls.env.flush_all()

    @classmethod
    def _occupy(cls, company, location):
        package = cls.env["stock.package"].with_company(company).create(
            {"name": f"PACK-SOC-{location.id}", "company_id": company.id}
        )
        cls.env["stock.quant"].with_company(company).create(
            {
                "product_id": cls.product.id,
                "location_id": location.id,
                "quantity": 1.0,
                "package_id": package.id,
                "owner_id": cls.owner.id,
            }
        )
        cls.env["wms.pallet"].with_company(company).create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 1,
                "dimension_id": cls.dimension.id,
                "package_id": package.id,
                "company_id": company.id,
            }
        )

    def _plans(self, plan_type):
        return self.env["wms.reorg.plan"].search(
            [("plan_type", "=", plan_type), ("company_id", "=", self.company_b.id)]
        )

    def test_daily_cron_proposes_a_plan_to_the_other_company(self):
        run_as_cron(self.env, "wms_optimizer.ir_cron_wms_reorg_daily_consolidation")

        plan = self._plans("daily")
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan.state, "proposed")
        self.assertEqual(len(plan.line_ids), 2)
        self.assertEqual(plan.line_ids.pallet_id.company_id, self.company_b)
        self.assertEqual(plan.line_ids.dest_location_id.company_id, self.company_b)

    def test_weekly_cron_proposes_a_plan_to_the_other_company(self):
        run_as_cron(self.env, "wms_optimizer.ir_cron_wms_reorg_weekly_client_grouping")

        plan = self._plans("weekly")
        self.assertEqual(len(plan), 1)
        self.assertEqual(len(plan.line_ids), 2)
        self.assertEqual(plan.line_ids.pallet_id.company_id, self.company_b)

    def test_each_company_is_planned_under_itself_only(self):
        """Relecture : ``with_company`` laissait les autres sociétés dans
        ``env.companies`` ; le moteur y aurait pris des bacs de destination."""
        Plan = self.env.registry["wms.reorg.plan"]
        plans = self.env["wms.reorg.plan"].with_context(
            allowed_company_ids=(self.env.company | self.company_b).ids
        )
        seen = []

        def record(plan_model):
            seen.append((plan_model.env.company, plan_model.env.companies))
            return plan_model.browse()

        for cron, method in (
            ("action_run_daily_consolidation", "_wms_run_daily_consolidation"),
            ("action_run_weekly_client_grouping", "_wms_run_weekly_client_grouping"),
        ):
            with self.subTest(cron=cron), patch.object(Plan, method, record):
                seen.clear()
                getattr(plans, cron)()
                self.assertIn(self.company_b, [company for company, _ in seen])
                for company, companies in seen:
                    self.assertEqual(companies, company)
