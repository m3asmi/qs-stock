# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Les mouvements refusés s'analysent en nombre : leurs entiers sont des ids."""
from datetime import datetime

from lxml import etree

from odoo.tests.common import TransactionCase, new_test_user, tagged

from .common import ActionAnalysis


@tagged("at_install", "-post_install")
class TestAnalysisViews(TransactionCase):
    def test_refusals_are_counted_never_summed(self):
        manager = new_test_user(
            self.env,
            login="analysis_zone_manager",
            groups="base.group_user,stock.group_stock_manager",
        )
        # Personne n'a le droit de créer une trace : elle s'écrit en superutilisateur.
        Refusal = self.env["wms.zone.refusal"].sudo()
        for moment, destination in (
            (datetime(2026, 5, 4), "Froid analyse"),
            (datetime(2026, 5, 9), "Froid analyse"),
            (datetime(2026, 6, 1), "Frais analyse"),
        ):
            Refusal.create(
                {
                    "refusal_date": moment,
                    "location_dest_name": destination,
                    "user_id": manager.id,
                    "company_id": self.env.company.id,
                }
            )

        analysis = ActionAnalysis(
            self.env, "wms_zone_constraint.action_wms_zone_refusal", manager
        )

        self.assertEqual(analysis.modes, ["list", "form", "pivot", "graph"])
        self.assertEqual(analysis.measures("pivot"), set())
        self.assertEqual(analysis.measures("graph"), set())
        domain = [("location_dest_name", "like", "% analyse")]
        _cells, rows, columns, total = analysis.groups("pivot", domain)
        self.assertEqual(total[0]["__count"], 3)
        self.assertEqual(
            {group["location_dest_name"]: group["__count"] for group in rows},
            {"Froid analyse": 2, "Frais analyse": 1},
        )
        self.assertEqual([group["__count"] for group in columns], [2, 1])
        bars = analysis.groups("graph", domain)[0]
        self.assertEqual([group["__count"] for group in bars], [2, 1])

    def test_zone_categories_have_their_search_view(self):
        action = self.env.ref("wms_zone_constraint.action_wms_zone_category")
        self.assertEqual(
            action.search_view_id,
            self.env.ref("wms_zone_constraint.view_wms_zone_category_search"),
        )
        search = etree.fromstring(
            self.env["wms.zone.category"].get_view(
                action.search_view_id.id, "search"
            )["arch"]
        )
        self.assertEqual(search.xpath("./field/@name"), ["name", "code"])
        self.assertEqual(search.xpath("./filter/@name"), ["inactive"])
