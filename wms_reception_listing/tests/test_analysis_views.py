# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""L'analyse des listings : des lignes de fichier comptées, additives par client."""

from datetime import date

from odoo.tests import new_test_user, tagged

from odoo.addons.wms_zone_constraint.tests.common import ActionAnalysis

from .common import ReceptionListingCase, make_xlsx

HEADER = [
    "client_ref", "product_ref", "designation", "quantity",
    "pallet_ref", "cartons/palette", "lot", "dlc",
]
VALID = ["CLI-1", "PA-001", "Produit A", 10, "PAL-1", 10, "LOT-1", date(2027, 1, 1)]
MISSING_PRODUCT = ["CLI-2", "", "Produit A", 10, "PAL-2", 10, "LOT-2", date(2027, 1, 1)]


@tagged("at_install", "-post_install")
class TestAnalysisViews(ReceptionListingCase):
    def test_the_counters_of_listings_add_up(self):
        operator = new_test_user(
            self.env,
            login="analysis_listing_operator",
            groups="base.group_user,stock.group_stock_user",
        )
        self._import(make_xlsx([HEADER, VALID, MISSING_PRODUCT]), "premier.xlsx")
        self._import(make_xlsx([HEADER, VALID]), "second.xlsx")

        analysis = ActionAnalysis(
            self.env, "wms_reception_listing.wms_reception_listing_action", operator
        )

        self.assertEqual(analysis.modes, ["list", "form", "pivot", "graph"])
        self.assertEqual(
            analysis.measures("pivot"),
            {
                "imported_count",
                "rejected_count",
                "valid_count",
                "missing_data_count",
                "duplicate_count",
                "unknown_product_count",
                "inconsistent_count",
                "missing_dlc_count",
                "missing_lot_count",
            },
        )
        self.assertEqual(analysis.measures("graph"), analysis.measures("pivot"))
        domain = [("owner_id", "=", self.owner.id)]
        total = analysis.groups("pivot", domain)[3][0]
        self.assertEqual(total["__count"], 2)
        self.assertEqual(total["valid_count:sum"], 2)
        self.assertEqual(total["rejected_count:sum"], 1)
        self.assertEqual(total["missing_data_count:sum"], 1)
        bars = analysis.groups("graph", domain)[0]
        self.assertEqual([group["__count"] for group in bars], [2])
