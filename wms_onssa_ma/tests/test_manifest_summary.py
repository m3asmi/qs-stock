# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

import re

from odoo.modules.module import get_manifest
from odoo.tests.common import TransactionCase, tagged

SUMMARY_COUNTS = re.compile(r"(\d+) agréments, (\d+) sous-catégories")


@tagged("at_install", "-post_install")
class TestOnssaManifestSummary(TransactionCase):
    """Le résumé du manifeste compte les catégories que le module crée lui-même."""

    def test_summary_counts_match_module_data(self):
        summary = get_manifest("wms_onssa_ma")["summary"]
        match = SUMMARY_COUNTS.search(summary)
        self.assertTrue(match, f"Résumé sans les deux nombres attendus : {summary!r}")
        approvals, subcategories = (int(n) for n in match.groups())

        # Seules les catégories du module : une couche client en ajoute d'autres.
        res_ids = self.env["ir.model.data"].search([
            ("module", "=", "wms_onssa_ma"),
            ("model", "=", "wms.zone.category"),
        ]).mapped("res_id")
        categories = self.env["wms.zone.category"].browse(res_ids)
        masters = categories.filtered(lambda c: not c.parent_id)

        self.assertTrue(all(masters.mapped("onssa_master")))
        self.assertEqual(approvals, len(masters))
        self.assertEqual(subcategories, len(categories - masters))
