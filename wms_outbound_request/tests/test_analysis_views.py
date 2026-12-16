# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""L'analyse des demandes de sortie : des lignes comptées, additives par client."""

from odoo.tests import new_test_user
from odoo.tests.common import tagged

from odoo.addons.wms_zone_constraint.tests.common import ActionAnalysis

from .common import HEADER, OutboundRequestCase


@tagged("at_install", "-post_install")
class TestAnalysisViews(OutboundRequestCase):
    def test_the_counters_of_requests_add_up(self):
        operator = new_test_user(
            self.env,
            login="analysis_outbound_operator",
            groups="base.group_user,stock.group_stock_user",
        )
        accepted = ["REF-1", "PA-082", "Article A 082", 10, "carton", "", "", ""]
        unknown = ["REF-2", "INCONNU-082", "Inconnu", 5, "carton", "", "", ""]
        self._import(self._make_request(), [list(HEADER), accepted, unknown])
        self._import(self._make_request(), [list(HEADER), accepted])

        analysis = ActionAnalysis(
            self.env, "wms_outbound_request.wms_outbound_request_action", operator
        )

        self.assertEqual(analysis.modes, ["list", "form", "pivot", "graph"])
        self.assertEqual(
            analysis.measures("pivot"),
            {
                "read_row_count",
                "blank_row_count",
                "accepted_count",
                "rejected_count",
                "partial_count",
                "missing_data_count",
                "duplicate_count",
                "unknown_product_count",
                "unavailable_count",
                "owner_mismatch_count",
                "invalid_unit_count",
            },
        )
        self.assertEqual(analysis.measures("graph"), analysis.measures("pivot"))
        domain = [("owner_id", "=", self.alpha.id)]
        total = analysis.groups("pivot", domain)[3][0]
        self.assertEqual(total["__count"], 2)
        self.assertEqual(total["read_row_count:sum"], 3)
        self.assertEqual(total["accepted_count:sum"], 2)
        self.assertEqual(total["rejected_count:sum"], 1)
        self.assertEqual(total["unknown_product_count:sum"], 1)
        bars = analysis.groups("graph", domain)[0]
        self.assertEqual([group["accepted_count:sum"] for group in bars], [2])
