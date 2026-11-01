# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""L'analyse des épisodes : un pic, un soutenu, une valeur ne s'additionnent pas."""
from datetime import datetime

from odoo.tests import new_test_user, tagged

from odoo.addons.wms_forfait_overrun.models.wms_overrun_episode import TOLERATED
from odoo.addons.wms_zone_constraint.tests.common import ActionAnalysis

from .test_overrun_episode import TestWmsOverrunEpisodeBase


@tagged("at_install", "-post_install")
class TestOverrunEpisodeAnalysis(TestWmsOverrunEpisodeBase):
    def _episode(self, owner, contract, day, values):
        return self.Episode.create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "start_datetime": datetime(2026, 5, day),
                "state": TOLERATED,
                **values,
            }
        )

    def test_episodes_read_by_their_own_aggregator_currency_first(self):
        reader = new_test_user(
            self.env,
            login="analysis_overrun_reader",
            groups="base.group_user,wms_3pl_billing.group_resp_admin",
        )
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Analyse", 1000.0
        )
        self._episode(
            owner,
            contract,
            1,
            {
                "duration_hours": 10.0,
                "peak_overrun": 40,
                "sustained_overrun": 10,
                "surplus_avg_declared_value": 10.0,
                "surplus_declared_value": 100.0,
            },
        )
        self._episode(
            owner,
            contract,
            10,
            {
                "duration_hours": 20.0,
                "peak_overrun": 60,
                "sustained_overrun": 30,
                "surplus_avg_declared_value": 30.0,
                "surplus_declared_value": 900.0,
            },
        )
        company_currency = self.env.company.currency_id
        other_currency = (
            self.env["res.currency"]
            .with_context(active_test=False)
            .search([("id", "!=", company_currency.id)], limit=1)
        )
        # Un épisode prend la devise de son contrat : un client peut en avoir deux.
        other_contract = self.env["contract.contract"].create(
            {
                "name": "Contrat Client Analyse, autre devise",
                "partner_id": owner.id,
                "manual_currency_id": other_currency.id,
            }
        )
        self._episode(owner, other_contract, 20, {"surplus_declared_value": 5000.0})

        analysis = ActionAnalysis(
            self.env, "wms_forfait_overrun.action_wms_overrun_episode", reader
        )

        self.assertEqual(analysis.modes, ["list", "form", "pivot", "graph"])
        self.assertEqual(
            analysis.measures("pivot"),
            {
                "duration_hours",
                "peak_overrun",
                "sustained_overrun",
                "surplus_avg_declared_value",
                "surplus_declared_value",
            },
        )
        self.assertEqual(
            analysis.measures("graph"),
            {"duration_hours", "peak_overrun", "sustained_overrun"},
        )
        self.assertEqual(analysis.arch("graph").get("stacked"), "0")
        self.assertEqual(
            analysis.arch("pivot").xpath("./field[@type='col']/@name"),
            ["currency_id", "start_datetime"],
        )

        domain = [("owner_id", "=", owner.id)]
        columns = analysis.groups("pivot", domain)[2]
        by_currency = {group["currency_id"][0]: group for group in columns}
        self.assertEqual(
            by_currency[company_currency.id]["surplus_declared_value:max"], 900.0
        )
        self.assertEqual(
            by_currency[other_currency.id]["surplus_declared_value:max"], 5000.0
        )
        own_currency = analysis.groups(
            "pivot", domain + [("currency_id", "=", company_currency.id)]
        )[3][0]
        self.assertEqual(own_currency["peak_overrun:max"], 60)
        self.assertEqual(own_currency["sustained_overrun:max"], 30)
        self.assertEqual(own_currency["surplus_avg_declared_value:avg"], 20.0)
        self.assertEqual(own_currency["duration_hours:sum"], 30.0)
        bar = analysis.groups("graph", domain)[0][0]
        self.assertEqual(bar["peak_overrun:max"], 60)
