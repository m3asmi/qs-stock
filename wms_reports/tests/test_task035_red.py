# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""
TASK-035 RED phase test: verifies that the UNMODIFIED code raises QWebException
when the stock/expedition reports are rendered with a partner whose lang is 'fr_FR'
(inactive in res.lang).

template line: owner.lang if owner else 'fr_FR'
→ when owner.lang == 'fr_FR' (inactive) the code returns 'fr_FR' as doc_lang
→ t-lang="doc_lang" raises QWebException: Invalid language code: fr_FR

This test is expected to FAIL against the unmodified code and PASS after the fix.
"""
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install", "wms_reports_red")
class TestTask035Red(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        # Create an owner partner and force its lang to fr_FR via raw SQL
        # (fr_FR is in res_lang table but inactive — ORM would reject it)
        cls.owner_fr = cls.env["res.partner"].create(
            {"name": "Client FR Test", "is_company": True}
        )
        # Bypass ORM lang validation: set lang directly in DB
        cls.env.cr.execute(
            "UPDATE res_partner SET lang = 'fr_FR' WHERE id = %s",
            (cls.owner_fr.id,),
        )
        cls.env.cache.invalidate()

    def test_stock_renders_html_inactive_owner_lang_crashes(self):
        """RED: stock report with owner.lang='fr_FR' (inactive) → doc_lang='fr_FR' → QWebException.

        Unmodified code: doc_lang = owner.lang if owner else 'fr_FR'
        owner.lang == 'fr_FR' (inactive) → doc_lang = 'fr_FR' → crash.
        After fix: doc_lang = validated active lang → no crash.
        """
        wizard = self.env["wms.report.stock.wizard"].create(
            {
                "owner_ids": [self.owner_fr.id],
                "date": "2026-06-01",
            }
        )
        data = {
            "owner_id": self.owner_fr.id,
            "owner_name": self.owner_fr.name,
            "date": "2026-06-01",
        }
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_stock_by_client",
            wizard.ids,
            data=data,
        )
        self.assertTrue(html, "Render returned empty bytes — lang resolution failed")

    def test_expedition_renders_html_inactive_owner_lang_crashes(self):
        """RED: expedition report with owner.lang='fr_FR' (inactive) → QWebException."""
        wizard = self.env["wms.report.expedition.wizard"].create(
            {
                "owner_ids": [self.owner_fr.id],
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
            }
        )
        data = {
            "owner_id": self.owner_fr.id,
            "owner_name": self.owner_fr.name,
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        }
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_expedition_by_client",
            wizard.ids,
            data=data,
        )
        self.assertTrue(html, "Render returned empty bytes — lang resolution failed")
