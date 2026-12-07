# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le client des éditions du tableau de bord est facultatif et multiple.

Vide = tous les clients de la société courante ; un ou plusieurs = ces clients
seulement. Chaque ligne nomme son client quand plusieurs sortent, et les
critères choisis sont imprimés en tête du PDF et du XLSX.
"""
import io
import zipfile
from datetime import timedelta

import openpyxl

from odoo import fields
from odoo.tests.common import TransactionCase

from .common import wms_category_vals, wms_product_category_vals
from .test_dashboard_client_reports import TestDashboardClientReportsBase

PALLET = "report.wms_dashboard.report_wms_dashboard_pallet_situation"
MONTH_END = "report.wms_dashboard.report_wms_dashboard_month_end"
ALERT = "report.wms_dashboard.report_wms_dashboard_expiry_alert"
MOVEMENT = "report.wms_dashboard.report_wms_dashboard_movement"


def _sheet_values(content):
    sheet = openpyxl.load_workbook(io.BytesIO(content)).active
    return [[cell.value for cell in row] for row in sheet.iter_rows()]


class TestDashboardReportsOwnerFilter(TestDashboardClientReportsBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # Un troisième client, avec des lots à l'alerte, que les filtres à
        # deux clients ne doivent jamais montrer.
        cls.owner_c = env["res.partner"].create({"name": "Client Reports C"})
        pallet_c = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_c.id,
                "product_id": cls.product.id,
                "carton_qty": 5,
                "dimension_id": cls.dimension.id,
            }
        )
        pallet_c.package_id = env["stock.package"].create(
            {
                "name": "PAL-%s" % pallet_c.name,
                "location_id": env.ref("stock.stock_location_stock").id,
            }
        )
        pallet_c.state = "stored"
        cls.pallet_c = pallet_c
        env["wms.pallet.lot"].create(
            {
                "pallet_id": pallet_c.id,
                "lot_id": cls.lot_b.id,
                "expiry_date": cls.near_date,
                "carton_qty": 5,
            }
        )

    def _owners(self, records):
        return records.owner_id

    def test_empty_means_every_client(self):
        for lines in (
            self.env[PALLET]._get_pallets([], False),
            self.env[MONTH_END]._get_lot_lines([], False),
            sum(self.env[ALERT]._get_alert_lines([]), self.env["wms.pallet.lot"]),
        ):
            self.assertLessEqual(
                {self.owner_a, self.owner_b, self.owner_c}, set(self._owners(lines))
            )

    def test_two_clients_are_exactly_those_two(self):
        both = [self.owner_a.id, self.owner_b.id]
        for lines in (
            self.env[PALLET]._get_pallets(both, False),
            self.env[MONTH_END]._get_lot_lines(both, False),
            sum(self.env[ALERT]._get_alert_lines(both), self.env["wms.pallet.lot"]),
        ):
            self.assertEqual(set(self._owners(lines)), {self.owner_a, self.owner_b})

    def test_one_client_is_as_before(self):
        for lines in (
            self.env[PALLET]._get_pallets([self.owner_a.id], False),
            self.env[MONTH_END]._get_lot_lines([self.owner_a.id], False),
            self.env[MONTH_END]._get_lot_lines(self.owner_a.id, False),
        ):
            self.assertEqual(set(self._owners(lines)), {self.owner_a})
        values = self.env[MONTH_END]._get_report_values(
            [], {"owner_ids": [self.owner_a.id], "only_in_stock": False}
        )
        self.assertFalse(values["show_owner"])
        self.assertEqual(values["owner_label"], self.owner_a.name)
        self.assertEqual(values["owner_title"], "Client")

    def test_criteria_name_the_clients(self):
        report = self.env[MONTH_END]
        everyone = report._get_report_values([], {"owner_ids": [], "only_in_stock": False})
        self.assertEqual(everyone["owner_label"], "Tous les clients")
        self.assertTrue(everyone["show_owner"])
        two = report._get_report_values(
            [], {"owner_ids": [self.owner_a.id, self.owner_b.id], "only_in_stock": False}
        )
        self.assertEqual(
            two["owner_label"], f"{self.owner_a.name}, {self.owner_b.name}"
        )
        self.assertEqual(two["owner_title"], "Clients")
        self.assertTrue(two["show_owner"])

    def test_pdf_head_lists_the_criteria_and_each_line_its_client(self):
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_dashboard.action_report_wms_dashboard_month_end",
            [],
            data={"owner_ids": [], "only_in_stock": True},
        )
        html = html.decode()
        self.assertIn("Tous les clients", html)
        self.assertIn("Uniquement en stock", html)
        self.assertIn("<th>Client</th>", html)
        self.assertIn(self.owner_a.name, html)
        self.assertIn(self.owner_b.name, html)

    def test_xlsx_head_lists_the_criteria_and_each_line_its_client(self):
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(
            "wms_dashboard.report_wms_dashboard_month_end",
            [],
            {"owner_ids": [self.owner_a.id, self.owner_b.id], "only_in_stock": False},
        )
        rows = _sheet_values(content)
        self.assertIn(f"{self.owner_a.name}, {self.owner_b.name}", rows[0][0])
        self.assertIn("Uniquement en stock : non", rows[1][0])
        self.assertEqual(rows[2][0], "Client")
        self.assertEqual(
            {row[0] for row in rows[3:] if row[0]}, {self.owner_a.name, self.owner_b.name}
        )

    def test_xlsx_client_name_is_never_a_formula(self):
        self.owner_a.name = "=1+1"
        for report, data in (
            ("wms_dashboard.report_wms_dashboard_month_end", {"only_in_stock": False}),
            ("wms_dashboard.report_wms_dashboard_pallet_situation", {"only_in_stock": False}),
        ):
            with self.subTest(report=report):
                content, _fmt = self.env["ir.actions.report"]._render_xlsx(
                    report, [], {**data, "owner_ids": []}
                )
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    xml = archive.read("xl/worksheets/sheet1.xml").decode()
                    shared = archive.read("xl/sharedStrings.xml").decode()
                self.assertNotIn("<f>", xml)
                self.assertIn("=1+1", shared)

    def test_single_client_keeps_its_columns(self):
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(
            "wms_dashboard.report_wms_dashboard_month_end",
            [],
            {"owner_ids": [self.owner_a.id], "only_in_stock": False},
        )
        rows = _sheet_values(content)
        self.assertEqual(rows[2][0], "Article")

    def test_empty_message_does_not_name_a_client(self):
        lonely = self.env["res.partner"].create({"name": "Client Reports Seul"})
        for action, data in (
            ("action_report_wms_dashboard_month_end", {"only_in_stock": False}),
            ("action_report_wms_dashboard_pallet_situation", {"only_in_stock": False}),
        ):
            for owner_ids in ([lonely.id], [lonely.id, lonely.copy().id]):
                html, _mime = self.env["ir.actions.report"]._render_qweb_html(
                    "wms_dashboard." + action, [], data={**data, "owner_ids": owner_ids}
                )
                html = html.decode()
                self.assertIn("pour les critères choisis", html)
                self.assertNotIn("pour ce client", html)
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(
            "wms_dashboard.report_wms_dashboard_pallet_situation",
            [],
            {"owner_ids": [lonely.id], "only_in_stock": False},
        )
        self.assertIn("critères choisis", _sheet_values(content)[3][0])

    def test_alert_xlsx_names_the_client_of_each_line(self):
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(
            "wms_dashboard.report_wms_dashboard_expiry_alert",
            [],
            {"owner_ids": []},
        )
        rows = _sheet_values(content)
        self.assertIn("Tous les clients", rows[0][0])
        self.assertEqual(rows[2][0], "Client")
        owners = {row[0] for row in rows[3:] if row[0] and row[0].startswith("Client Reports")}
        self.assertLessEqual({self.owner_a.name, self.owner_b.name}, owners)

    def test_pallet_wizard_domain_follows_the_filter(self):
        wizard = self.env["wms.dashboard.pallet.report.wizard"].create(
            {"owner_ids": [self.owner_a.id, self.owner_b.id], "only_in_stock": True}
        )
        found = self.env["wms.pallet"].search(wizard._pallet_domain())
        self.assertEqual(set(found.owner_id), {self.owner_a, self.owner_b})
        wizard.owner_ids = False
        self.assertLessEqual(
            {self.owner_a, self.owner_b, self.owner_c},
            set(self.env["wms.pallet"].search(wizard._pallet_domain()).owner_id),
        )
        self.assertEqual(wizard._report_data()["owner_ids"], [])

    def test_wizards_print_without_a_client(self):
        for model in (
            "wms.dashboard.pallet.report.wizard",
            "wms.dashboard.month.end.wizard",
            "wms.dashboard.expiry.alert.wizard",
            "wms.dashboard.movement.wizard",
        ):
            wizard = self.env[model].create({})
            self.assertTrue(wizard.action_print_pdf())
            self.assertTrue(wizard.action_print_xlsx())


class TestDashboardMovementOwnerFilter(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.owner_a = env["res.partner"].create({"name": "Mouvement Client A"})
        cls.owner_b = env["res.partner"].create({"name": "Mouvement Client B"})
        cls.owner_c = env["res.partner"].create({"name": "Mouvement Client C"})
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre Mouvement Filtre", "TEST_MOVE_FILTER")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Article Mouvement Filtre",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")
        cls.warehouse = env["stock.warehouse"].search(
            [("company_id", "=", env.company.id)], limit=1
        )
        cls.stock = cls.warehouse.lot_stock_id
        cls.customer = env.ref("stock.stock_location_customers")
        cls.report = env[MOVEMENT]
        cls.line_a = cls._shipment(cls.owner_a, "A")
        cls.line_b = cls._shipment(cls.owner_b, "B")
        cls.line_c = cls._shipment(cls.owner_c, "C")

    @classmethod
    def _shipment(cls, owner, suffix):
        env = cls.env
        package = env["stock.package"].create({"name": "PACK-MVT-%s" % suffix})
        env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": cls.product.id,
                "carton_qty": 5,
                "dimension_id": cls.dimension.id,
                "package_id": package.id,
            }
        )
        picking = env["stock.picking"].create(
            {
                "picking_type_id": cls.warehouse.out_type_id.id,
                "location_id": cls.stock.id,
                "location_dest_id": cls.customer.id,
            }
        )
        move = env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": cls.product.id,
                "product_uom_qty": 5,
                "uom_id": cls.product.uom_id.id,
                "location_id": cls.stock.id,
                "location_dest_id": cls.customer.id,
                "date": "%s 10:00:00" % fields.Date.today(),
                "state": "done",
            }
        )
        return env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": cls.product.id,
                "uom_id": cls.product.uom_id.id,
                "location_id": cls.stock.id,
                "location_dest_id": cls.customer.id,
                "quantity": 5,
                "package_id": package.id,
            }
        )

    def _lines(self, owner_ids):
        return self.report._get_move_lines(owner_ids, False, False, "both")

    def test_empty_means_every_client(self):
        lines = self._lines([])
        self.assertLessEqual(self.line_a | self.line_b | self.line_c, lines)

    def test_two_clients_are_exactly_those_two(self):
        lines = self._lines([self.owner_a.id, self.owner_b.id])
        self.assertEqual(lines, self.line_a | self.line_b)

    def test_one_client_is_as_before(self):
        self.assertEqual(self._lines([self.owner_a.id]), self.line_a)
        self.assertEqual(self._lines(self.owner_a.id), self.line_a)

    def test_each_line_names_its_client_and_the_head_the_criteria(self):
        data = {
            "owner_ids": [self.owner_a.id, self.owner_b.id],
            "direction": "out",
            "product_id": self.product.id,
        }
        values = self.report._get_report_values([], data)
        self.assertTrue(values["show_owner"])
        self.assertEqual(
            {values["line_owners"][line.id] for line in values["docs"]},
            {self.owner_a, self.owner_b},
        )
        self.assertIn("Sens : Sorties", values["criteria"])
        self.assertIn(self.product.display_name, values["criteria"])
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_dashboard.action_report_wms_dashboard_movement", [], data=data
        )
        html = html.decode()
        self.assertIn(self.owner_a.name, html)
        self.assertIn(self.owner_b.name, html)
        self.assertNotIn(self.owner_c.name, html)
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(
            "wms_dashboard.report_wms_dashboard_movement", [], data
        )
        rows = _sheet_values(content)
        self.assertIn(self.owner_a.name, rows[0][0])
        self.assertIn("Sens : Sorties", rows[1][0])
        self.assertEqual(rows[2][0], "Client")
        self.assertEqual(
            {row[0] for row in rows[3:] if row[0]}, {self.owner_a.name, self.owner_b.name}
        )

    def test_empty_message_does_not_name_a_client(self):
        lonely = self.env["res.partner"].create({"name": "Mouvement Seul"})
        data = {"owner_ids": [lonely.id]}
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_dashboard.action_report_wms_dashboard_movement", [], data=data
        )
        html = html.decode()
        self.assertIn("Aucun mouvement pour les critères choisis", html)
        self.assertNotIn("pour ce client", html)


class TestDashboardReportsCompanyScope(TransactionCase):
    """Les éditions ne rendent que la société courante, même quand
    plusieurs sociétés sont cochées et que le client est vide ou celui d'une
    autre société."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company_a = env.company
        cls.company_b = env["res.company"].create({"name": "Édition Société B"})
        cls.owner_a = env["res.partner"].create({"name": "Société Client A"})
        cls.owner_b = env["res.partner"].create({"name": "Société Client B"})
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre Société", "TEST_COMPANY_SCOPE")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Article Société",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")
        cls.in_a = cls._make(cls.company_a, cls.owner_a, "A")
        cls.in_b = cls._make(cls.company_b, cls.owner_b, "B")
        cls.env_ab = env(
            context=dict(env.context, allowed_company_ids=[cls.company_a.id, cls.company_b.id])
        )

    @classmethod
    def _make(cls, company, owner, tag):
        """Une palette rangée avec un lot proche de la péremption, et une
        sortie faite, dans cette société."""
        env = cls.env["res.partner"].with_company(company).env
        warehouse = env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
        stock = warehouse.lot_stock_id
        customer = env.ref("stock.stock_location_customers")
        package = env["stock.package"].create(
            {"name": "PACK-SOC-%s" % tag, "location_id": stock.id}
        )
        # La position d'une palette rangée vient du contenu de son colis.
        env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": stock.id,
                "quantity": 5,
                "package_id": package.id,
                "owner_id": owner.id,
            }
        )
        pallet = env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": cls.product.id,
                "carton_qty": 5,
                "dimension_id": cls.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        lot = env["stock.lot"].create(
            {"name": "LOT-SOC-%s" % tag, "product_id": cls.product.id}
        )
        pallet_lot = env["wms.pallet.lot"].create(
            {
                "pallet_id": pallet.id,
                "lot_id": lot.id,
                "expiry_date": fields.Date.today() + timedelta(days=3),
                "carton_qty": 5,
            }
        )
        picking = env["stock.picking"].create(
            {
                "picking_type_id": warehouse.out_type_id.id,
                "location_id": stock.id,
                "location_dest_id": customer.id,
            }
        )
        move = env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": cls.product.id,
                "product_uom_qty": 5,
                "uom_id": cls.product.uom_id.id,
                "location_id": stock.id,
                "location_dest_id": customer.id,
                "date": "%s 10:00:00" % fields.Date.today(),
                "state": "done",
            }
        )
        move_line = env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": cls.product.id,
                "uom_id": cls.product.uom_id.id,
                "location_id": stock.id,
                "location_dest_id": customer.id,
                "quantity": 5,
                "package_id": package.id,
            }
        )
        return {"pallet": pallet, "pallet_lot": pallet_lot, "move_line": move_line}

    def _reads(self, owner_ids):
        env = self.env_ab
        expired, near = env[ALERT]._get_alert_lines(owner_ids)
        return {
            "pallet": env[PALLET]._get_pallets(owner_ids, False),
            "pallet_lot": env[MONTH_END]._get_lot_lines(owner_ids, False),
            "alert": expired | near,
            "move_line": env[MOVEMENT]._get_move_lines(owner_ids, False, False, "both"),
        }

    def test_reports_never_read_another_company(self):
        for owner_ids in ([], [self.owner_b.id]):
            with self.subTest(owner_ids=owner_ids):
                reads = self._reads(owner_ids)
                self.assertNotIn(self.in_b["pallet"], reads["pallet"])
                self.assertNotIn(self.in_b["pallet_lot"], reads["pallet_lot"])
                self.assertNotIn(self.in_b["pallet_lot"], reads["alert"])
                self.assertNotIn(self.in_b["move_line"], reads["move_line"])

    def test_reports_keep_the_current_company(self):
        reads = self._reads([])
        self.assertIn(self.in_a["pallet"], reads["pallet"])
        self.assertIn(self.in_a["pallet_lot"], reads["pallet_lot"])
        self.assertIn(self.in_a["pallet_lot"], reads["alert"])
        self.assertIn(self.in_a["move_line"], reads["move_line"])

    def test_deleted_clients_never_widen_to_every_client(self):
        gone = self.env["res.partner"].create({"name": "Édition Supprimé"})
        gone_id = gone.id
        gone.unlink()
        data = {"owner_ids": [gone_id]}
        self.assertFalse(self.env[PALLET]._get_pallets([gone_id], False))
        self.assertFalse(self.env[MONTH_END]._get_lot_lines([gone_id], False))
        for model in (PALLET, MONTH_END, ALERT, MOVEMENT):
            values = self.env[model]._get_report_values([], data)
            self.assertFalse(values["docs"], model)
            self.assertNotEqual(values["owner_label"], "Tous les clients", model)

    def test_wizards_read_the_single_client_of_older_callers(self):
        owner = self.env["res.partner"].create({"name": "Ancien appelant"})
        for model in (
            "wms.dashboard.month.end.wizard",
            "wms.dashboard.expiry.alert.wizard",
            "wms.dashboard.movement.wizard",
            "wms.dashboard.pallet.report.wizard",
        ):
            created = self.env[model].create({"owner_id": owner.id})
            self.assertEqual(created.owner_ids, owner, model)
            defaulted = self.env[model].with_context(
                default_owner_id=owner.id
            ).create({})
            self.assertEqual(defaulted.owner_ids, owner, model)
