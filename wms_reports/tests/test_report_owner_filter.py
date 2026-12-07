# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le client des éditions Stock par client et Expéditions est facultatif et
multiple : vide = tous les clients de la société courante, un ou plusieurs =
ces clients seulement, et chaque ligne nomme son client quand plusieurs sortent.
"""
import io
import zipfile
from datetime import date, timedelta

import openpyxl

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from .test_carrier_note import _wms_category_vals

STOCK = "report.wms_reports.report_wms_stock_by_client"
EXPEDITION = "report.wms_reports.report_wms_expedition_by_client"


def _sheet_values(content):
    sheet = openpyxl.load_workbook(io.BytesIO(content)).active
    return [[cell.value for cell in row] for row in sheet.iter_rows()]


@tagged("post_install", "-at_install", "wms_reports")
class TestReportOwnerFilter(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.owner_a = env["res.partner"].create({"name": "Filtre Client A", "is_company": True})
        cls.owner_b = env["res.partner"].create({"name": "Filtre Client B", "is_company": True})
        cls.owner_c = env["res.partner"].create({"name": "Filtre Client C", "is_company": True})
        cls.warehouse = env["stock.warehouse"].search(
            [("company_id", "=", env.company.id)], limit=1
        )
        cls.stock = cls.warehouse.lot_stock_id
        cls.customer = env.ref("stock.stock_location_customers")
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = env["product.product"].create(
            {"name": "Article Filtre", "is_storable": True, **_wms_category_vals(env)}
        )
        cls.lines = {}
        for owner, qty in ((cls.owner_a, 10), (cls.owner_b, 7), (cls.owner_c, 3)):
            cls.lines[owner] = cls._ship(owner, qty)

    @classmethod
    def _ship(cls, owner, qty, company=None):
        """Du stock au nom du client, et une expédition faite de sa palette,
        dans la société courante ou dans ``company``."""
        env = cls.env
        warehouse, stock = cls.warehouse, cls.stock
        suffix = ""
        if company:
            env = env["res.partner"].with_company(company).env
            warehouse = env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
            stock = warehouse.lot_stock_id
            suffix = "-S%s" % company.id
        package = env["stock.package"].create({"name": "PACK-FILTRE-%s%s" % (owner.id, suffix)})
        env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": stock.id,
                "quantity": qty,
                "package_id": package.id,
                "owner_id": owner.id,
            }
        )
        pallet = env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": cls.product.id,
                "carton_qty": qty,
                "dimension_id": cls.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        picking = env["stock.picking"].create(
            {
                "picking_type_id": warehouse.out_type_id.id,
                "location_id": stock.id,
                "location_dest_id": cls.customer.id,
            }
        )
        move = env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": cls.product.id,
                "product_uom_qty": qty,
                "location_id": stock.id,
                "location_dest_id": cls.customer.id,
            }
        )
        line = env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": cls.product.id,
                "uom_id": cls.product.uom_id.id,
                "location_id": stock.id,
                "location_dest_id": cls.customer.id,
                "package_id": package.id,
                "quantity": qty,
            }
        )
        picking.move_ids.write({"state": "done"})
        picking.write({"state": "done"})
        return line

    def _stock_owners(self, owner_ids):
        today = date.today().isoformat()
        return {
            line.owner_id
            for line in self.env[STOCK]._get_stock_lines(owner_ids, today)
            if line.product_id == self.product
        }

    def test_stock_empty_means_every_client(self):
        self.assertEqual(
            self._stock_owners([]), {self.owner_a, self.owner_b, self.owner_c}
        )

    def test_stock_two_clients_are_exactly_those_two(self):
        self.assertEqual(
            self._stock_owners([self.owner_a.id, self.owner_b.id]),
            {self.owner_a, self.owner_b},
        )

    def test_stock_one_client_is_as_before(self):
        self.assertEqual(self._stock_owners([self.owner_a.id]), {self.owner_a})
        self.assertEqual(self._stock_owners(self.owner_a.id), {self.owner_a})

    def _receive_in_the_past(self, owner, qty):
        """A real done receipt whose move line carries the owner (the native
        owner of the 3PL flows), dated three days ago."""
        supplier = self.env["stock.location"].search([("usage", "=", "supplier")], limit=1)
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": qty,
                "uom_id": self.product.uom_id.id,
                "location_id": supplier.id,
                "location_dest_id": self.stock.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        move.move_line_ids.write({"quantity": qty, "owner_id": owner.id if owner else False})
        move.picked = True
        move._action_done()
        move.move_line_ids.write({"date": fields.Datetime.now() - timedelta(days=3)})
        return move

    def test_stock_past_date_filters_like_today(self):
        """Past date, from real done move lines carrying the owner: no client
        selected means every client, several or one mean those only, and stock
        without an owner is never shown."""
        # The owner is the native move-line owner set by the 3PL flows
        # (wms_reception_listing.py:673, wms_initial_stock_import.py:596), the
        # same source as the daily snapshots and stock.quant.owner_id.
        self._receive_in_the_past(self.owner_a, 5)
        self._receive_in_the_past(self.owner_b, 3)
        self._receive_in_the_past(None, 2)
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        report = self.env[STOCK]

        def owners(ids):
            return {
                line.owner_id
                for line in report._get_stock_lines(ids, yesterday)
                if line.product_id == self.product
            }

        self.assertEqual(owners([]), {self.owner_a, self.owner_b})
        self.assertEqual(owners([self.owner_a.id, self.owner_b.id]), {self.owner_a, self.owner_b})
        self.assertEqual(owners([self.owner_a.id]), {self.owner_a})
        self.assertEqual(owners([self.owner_b.id]), {self.owner_b})
        wizard = self.env["wms.report.stock.wizard"].create(
            {"owner_ids": [], "date": date.today() - timedelta(days=1)}
        )
        self.assertTrue(wizard.action_print_pdf())

    def test_owner_heading_follows_the_report_language(self):
        """Le titre du critère client suit la langue de l'édition (celle du
        client quand il est seul), pas celle de l'utilisateur ni le français
        du code."""
        lang = self.env["res.lang"]._activate_lang("ar_001")
        if not lang:
            self.skipTest("ar_001 cannot be activated")
        self.owner_a.lang = "ar_001"
        env = self.env(context=dict(self.env.context, lang="en_US"))
        data = {"owner_ids": [self.owner_a.id], "date": date.today().isoformat()}
        for model in (STOCK, EXPEDITION):
            with self.subTest(model=model):
                values = env[model]._get_report_values([], data)
                self.assertEqual(values["report_lang"], "ar_001")
                self.assertEqual(values["owner_title"], "العميل")
        data["owner_ids"] = []
        arabic_env = self.env(context=dict(self.env.context, lang="ar_001"))
        values = arabic_env[STOCK]._get_report_values([], data)
        self.assertEqual(values["report_lang"], "ar_001")
        self.assertEqual(values["owner_label"], "جميع العملاء")
        html, _mime = env["ir.actions.report"]._render_qweb_html(
            "wms_reports.action_report_wms_stock_by_client",
            [],
            data={"owner_ids": [self.owner_a.id], "date": data["date"]},
        )
        self.assertIn("العميل", html.decode())

    def _two_companies(self):
        """Société B, une vente de 77 de A (la société courante) faite en B, et
        un environnement où A et B sont cochées, A courante."""
        company_b = self.env["res.company"].create({"name": "Filtre Société B"})
        line_b = self._ship(self.owner_a, 77, company=company_b)
        env = self.env(
            context=dict(
                self.env.context, allowed_company_ids=[self.env.company.id, company_b.id]
            )
        )
        self.assertEqual(env.company, self.env.company)
        return env, line_b

    def test_stock_never_reads_another_company(self):
        """A et B cochées, A courante : le stock d'un client en B n'est ni dans
        l'édition de tous les clients, ni dans celle de ce client."""
        env, _line_b = self._two_companies()
        today = date.today().isoformat()
        for owner_ids in ([], [self.owner_a.id]):
            with self.subTest(owner_ids=owner_ids):
                quantities = [
                    line.quantity
                    for line in env[STOCK]._get_stock_lines(owner_ids, today)
                    if line.product_id == self.product
                ]
                self.assertIn(10, quantities)
                self.assertNotIn(77, quantities)

    def test_expedition_never_reads_another_company(self):
        env, line_b = self._two_companies()
        for owner_ids in ([], [self.owner_a.id]):
            with self.subTest(owner_ids=owner_ids):
                lines = env[EXPEDITION]._get_expedition_moves(owner_ids, False, False)
                self.assertIn(self.lines[self.owner_a], lines)
                self.assertNotIn(line_b, lines)

    def test_deleted_clients_never_widen_to_every_client(self):
        """Tous les clients demandés supprimés : l'édition ne rend rien et ne
        s'annonce pas comme celle de tous les clients."""
        gone = self.env["res.partner"].create({"name": "Filtre Supprimé"})
        gone_id = gone.id
        gone.unlink()
        data = {"owner_ids": [gone_id], "date": date.today().isoformat()}
        stock_values = self.env[STOCK]._get_report_values([], data)
        self.assertFalse(stock_values["docs"])
        self.assertNotEqual(stock_values["owner_label"], "Tous les clients")
        expedition_values = self.env[EXPEDITION]._get_report_values([], data)
        self.assertFalse(expedition_values["docs"])
        self.assertNotEqual(expedition_values["owner_label"], "Tous les clients")
        self.assertEqual(
            self.env[STOCK]._get_stock_lines([gone_id], data["date"]),
            self.env["stock.quant"],
        )
        self.assertFalse(self.env[EXPEDITION]._get_expedition_moves([gone_id], False, False))

    def test_xlsx_client_name_is_never_a_formula(self):
        self.owner_a.name = "=1+1"
        data = {"owner_ids": [], "date": date.today().isoformat()}
        content, _fmt = (
            self.env[STOCK]
            .with_context(active_model="wms.report.stock.wizard")
            .create_xlsx_report([], data)
        )
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            xml = archive.read("xl/worksheets/sheet1.xml").decode()
            shared = archive.read("xl/sharedStrings.xml").decode()
        self.assertNotIn("<f>", xml)
        self.assertIn("=1+1", shared)

    def test_stock_pdf_and_xlsx_head_and_client_column(self):
        data = {"owner_ids": [], "date": date.today().isoformat()}
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.action_report_wms_stock_by_client", [], data=data
        )
        html = html.decode()
        self.assertIn("Tous les clients", html)
        self.assertIn("<th>Client</th>", html)
        self.assertIn(self.owner_a.name, html)
        content, _fmt = (
            self.env[STOCK]
            .with_context(active_model="wms.report.stock.wizard")
            .create_xlsx_report([], data)
        )
        rows = _sheet_values(content)
        self.assertIn("Tous les clients", rows[0][0])
        self.assertEqual(rows[2][0], "Client")
        self.assertTrue({self.owner_a.name, self.owner_b.name} <= {row[0] for row in rows[3:]})

    def test_stock_one_client_keeps_its_columns_and_empty_message(self):
        data = {"owner_ids": [self.owner_a.id], "date": date.today().isoformat()}
        values = self.env[STOCK]._get_report_values([], data)
        self.assertFalse(values["show_owner"])
        self.assertEqual(values["owner_label"], self.owner_a.name)
        lonely = self.env["res.partner"].create({"name": "Filtre Seul"})
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.action_report_wms_stock_by_client",
            [],
            data={"owner_ids": [lonely.id, lonely.copy().id], "date": data["date"]},
        )
        html = html.decode()
        self.assertTrue("critères choisis" in html or "chosen criteria" in html)
        self.assertNotIn("pour ce client", html)
        self.assertNotIn("for this client", html)

    def test_expedition_empty_means_every_client(self):
        lines = self.env[EXPEDITION]._get_expedition_moves([], False, False)
        self.assertLessEqual(set(self.lines.values()), set(lines))

    def test_expedition_two_clients_are_exactly_those_two(self):
        lines = self.env[EXPEDITION]._get_expedition_moves(
            [self.owner_a.id, self.owner_b.id], False, False
        )
        self.assertEqual(lines, self.lines[self.owner_a] | self.lines[self.owner_b])

    def test_expedition_one_client_is_as_before(self):
        report = self.env[EXPEDITION]
        self.assertEqual(
            report._get_expedition_moves([self.owner_a.id], False, False),
            self.lines[self.owner_a],
        )
        self.assertEqual(
            report._get_expedition_moves(self.owner_a.id, False, False),
            self.lines[self.owner_a],
        )

    def test_expedition_each_line_names_its_client_and_the_head_the_criteria(self):
        data = {
            "owner_ids": [self.owner_a.id, self.owner_b.id],
            "date_from": "2026-01-01",
            "date_to": "2099-12-31",
        }
        values = self.env[EXPEDITION]._get_report_values([], data)
        self.assertTrue(values["show_owner"])
        self.assertEqual(values["owner_title"], "Clients")
        self.assertEqual(
            {values["line_owners"][line.id] for line in values["docs"]},
            {self.owner_a, self.owner_b},
        )
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.action_report_wms_expedition_by_client", [], data=data
        )
        html = html.decode()
        self.assertIn("Clients :", html)
        self.assertIn(self.owner_b.name, html)
        self.assertNotIn(self.owner_c.name, html)
        content, _fmt = (
            self.env[EXPEDITION]
            .with_context(active_model="wms.report.expedition.wizard")
            .create_xlsx_report([], data)
        )
        rows = _sheet_values(content)
        self.assertIn(f"{self.owner_a.name}, {self.owner_b.name}", rows[0][0])
        self.assertEqual(rows[2][0], "Client")
        self.assertEqual(
            {row[0] for row in rows[3:] if row[0]}, {self.owner_a.name, self.owner_b.name}
        )

    def test_expedition_empty_message_does_not_name_a_client(self):
        lonely = self.env["res.partner"].create({"name": "Filtre Expédition Seul"})
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.action_report_wms_expedition_by_client",
            [],
            data={"owner_ids": [lonely.id], "date_from": "2026-01-01", "date_to": "2099-12-31"},
        )
        html = html.decode()
        self.assertTrue("critères choisis" in html or "chosen criteria" in html)
        self.assertNotIn("pour ce client", html)
        self.assertNotIn("for this client", html)

    def test_wizards_print_without_a_client(self):
        for model in ("wms.report.stock.wizard", "wms.report.expedition.wizard"):
            wizard = self.env[model].create({})
            self.assertTrue(wizard.action_print_pdf())
            self.assertTrue(wizard.action_print_xlsx())

    def test_wizards_read_the_single_client_of_older_callers(self):
        for model in ("wms.report.stock.wizard", "wms.report.expedition.wizard"):
            created = self.env[model].create({"owner_id": self.owner_a.id})
            self.assertEqual(created.owner_ids, self.owner_a)
            defaulted = self.env[model].with_context(
                default_owner_id=self.owner_b.id
            ).create({})
            self.assertEqual(defaulted.owner_ids, self.owner_b)
            both = self.env[model].create(
                {"owner_id": self.owner_a.id, "owner_ids": [(6, 0, [self.owner_c.id])]}
            )
            self.assertEqual(both.owner_ids, self.owner_c)
