# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The title of the Stock by client PDF reads in French on a French database.

The source of the template is French and en.po translates it, which rewrites
the English value of the view: without its own fr.po entry the French
rendering falls back to that English value."""
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.convert import convert_file


@tagged("post_install", "-at_install", "wms_reports")
class TestStockByClientFrenchTitle(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        # As an upgrade of the module on a French database: the template is
        # written again from its file (English value = French source), then the
        # catalogues of every installed language are loaded together.
        convert_file(
            cls.env,
            "wms_reports",
            "report/wms_report_stock_by_client.xml",
            {},
            mode="update",
            noupdate=False,
        )
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_reports"], ["en_US", "fr_FR"], overwrite=True
        )
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Titre", "is_company": True, "lang": "fr_FR"}
        )

    def test_stock_by_client_title_is_french(self):
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": "2026-01-15",
        }
        # Printed by a French user: the template is compiled in their language.
        report = self.env["ir.actions.report"].with_context(lang="fr_FR")
        html, _mime = report._render_qweb_html(
            "wms_reports.action_report_wms_stock_by_client", [], data=data
        )
        html = html.decode()
        self.assertIn("<h2>Stock par client</h2>", html)
        self.assertNotIn("Stock by client", html)

    def test_stock_by_client_title_stays_english_in_english(self):
        view = self.env.ref("wms_reports.report_wms_stock_by_client")
        self.assertIn(
            "<h2>Stock by client</h2>", view.with_context(lang="en_US").arch_db
        )
