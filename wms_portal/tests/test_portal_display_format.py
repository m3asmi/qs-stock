# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le portail écrit dates et quantités au format de la langue du client.

Le parcours de démonstration du 20 octobre 2026 montrait, à un client
francophone, « Stock au 2026-10-20 » et des quantités « 31.0 » : la date ISO
et le point décimal d'un programme, pas ceux de sa langue.
"""
import io
import re
from datetime import datetime

from openpyxl import load_workbook

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import HttpCase

from .test_portal_http import _wms_produit_stockable


@tagged("post_install", "-at_install", "wms_portal")
class TestPortalDisplayFormat(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env["res.lang"]._activate_lang("fr_FR")
        env["ir.module.module"]._load_module_terms(["wms_portal"], ["fr_FR"])
        cls.owner = env["res.partner"].create(
            {"name": "Client Format 238", "lang": "fr_FR"}
        )
        env["res.users"].create(
            {
                "name": "Portail Format 238",
                "login": "portal_format_238",
                "email": "portal_format_238@example.com",
                "partner_id": cls.owner.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
                "password": "portal_format_238_pw",
            }
        )
        location = env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", env.company.id)],
            limit=1,
        )
        env["stock.quant"].sudo().create(
            {
                "product_id": _wms_produit_stockable(env, "ProduitFormat238").id,
                "location_id": location.id,
                "quantity": 31.0,
                "owner_id": cls.owner.id,
            }
        )
        cls.today = fields.Date.context_today(env["res.users"])

    def _quantity_cells(self, html):
        return re.findall(r'<td class="text-end">\s*([^<]*?)\s*</td>', html)

    def test_french_client_reads_french_dates_and_quantities(self):
        self.authenticate("portal_format_238", "portal_format_238_pw")
        stock = self.url_open("/my/stock")
        self.assertEqual(stock.status_code, 200)
        self.assertEqual(self._quantity_cells(stock.text), ["31,00"])

        form = self.url_open("/my/stock/history")
        token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', form.text)
        history = self.url_open(
            "/my/stock/history",
            data={
                "csrf_token": token.group(1),
                "history_date": self.today.isoformat(),
            },
        ).text
        self.assertEqual(self._quantity_cells(history), ["31,00"])
        heading = re.search(r"Stock au\s*([^<]+?)\s*</h5>", history)
        self.assertTrue(heading, "le titre du stock à la date est en français")
        self.assertEqual(heading.group(1), self.today.strftime("%d/%m/%Y"))

        export = self.env["wms.portal.stock.history"].create(
            {
                "owner_partner_ids": [(6, 0, self.owner.ids)],
                "history_date": self.today,
            }
        )
        pdf_html = (
            self.env["ir.actions.report"]
            .with_context(lang="fr_FR")
            ._render_qweb_html("wms_portal.report_stock_history_pdf", export.ids)[0]
            .decode()
        )
        self.assertRegex(
            pdf_html,
            r"Historique du stock —\s*%s" % re.escape(self.today.strftime("%d/%m/%Y")),
        )
        self.assertNotIn(self.today.isoformat(), pdf_html)

    def test_xlsx_writes_a_real_date_not_iso_text(self):
        """Le tableur reçoit une date qu'il affiche dans sa langue et sait trier."""
        self.authenticate("portal_format_238", "portal_format_238_pw")
        resp = self.url_open(
            "/my/stock/history/xlsx?history_date=%s" % self.today.isoformat()
        )
        self.assertEqual(resp.status_code, 200)
        sheet = load_workbook(io.BytesIO(resp.content)).active
        rows = list(sheet.iter_rows(min_row=2))
        self.assertTrue(rows, "la ligne de stock du client doit être exportée")
        date_cell = rows[0][-1]
        self.assertIsInstance(date_cell.value, datetime)
        self.assertEqual(date_cell.value.date(), self.today)
        self.assertEqual(date_cell.number_format, "mm-dd-yy")
        iso_texts = [
            cell.value
            for row in sheet.iter_rows()
            for cell in row
            if isinstance(cell.value, str)
            and re.search(r"\d{4}-\d{2}-\d{2}", cell.value)
        ]
        self.assertEqual(iso_texts, [])
