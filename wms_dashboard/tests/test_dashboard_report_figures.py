# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les chiffres des rapports client sont ceux de l'entrepôt.

- Le rapport des mouvements d'un mois tient les mouvements de ce mois local :
  une palette sortie à 0 h 30 le 1er août, heure marocaine, est une sortie
  d'août, et une sortie à 0 h 30 le 1er septembre n'en est pas une.
- « Uniquement en stock » liste le stock présent : une palette annoncée,
  jamais reçue, n'y figure pas (décision du 9 octobre 2026), et une palette
  entamée y compte les cartons qui lui restent.
"""
import io
from datetime import date

import xlsxwriter
from freezegun import freeze_time
from openpyxl import load_workbook

from odoo.tests.common import TransactionCase, tagged

from .common import wms_category_vals, wms_product_category_vals

TZ = "Africa/Casablanca"  # UTC+1 hors ramadan


@tagged("at_install", "-post_install")
class TestDashboardMovementLocalDay(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env.user.tz = TZ
        env.company.partner_id.tz = TZ
        cls.owner = env["res.partner"].create({"name": "Movement local day owner"})
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Movement local day cat", "TEST_MOVE_DAY")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Movement local day article",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        cls.warehouse = env["stock.warehouse"].search(
            [("company_id", "=", env.company.id)], limit=1
        )
        cls.stock = cls.warehouse.lot_stock_id
        cls.customer = env.ref("stock.stock_location_customers")
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")

    def _ship_pallet_at(self, utc_naive):
        package = self.env["stock.package"].create({"name": "MOVE-DAY-%s" % utc_naive})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.stock.id,
                "quantity": 5,
                "package_id": package.id,
                "owner_id": self.owner.id,
            }
        )
        self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "carton_qty": 5,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer.id,
                "owner_id": self.owner.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 5,
                "location_id": self.stock.id,
                "location_dest_id": self.customer.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.write({"package_id": package.id, "picked": True})
        with freeze_time(utc_naive):
            picking._action_done()
        self.assertEqual(picking.state, "done")
        return picking.move_line_ids

    def _august_lines(self):
        report = self.env["report.wms_dashboard.report_wms_dashboard_movement"]
        return report._get_move_lines(
            self.owner.id, date(2026, 8, 1).isoformat(), date(2026, 8, 31).isoformat(), "out"
        )

    def test_sortie_a_minuit_et_demie_le_premier_est_du_mois(self):
        # 1er août 0 h 30 à Casablanca = 31 juillet 23 h 30 UTC.
        line = self._ship_pallet_at("2026-07-31 23:30:00")
        self.assertIn(line, self._august_lines(), "an August exit is missing from August")

    def test_sortie_a_minuit_et_demie_apres_le_mois_n_en_est_pas(self):
        # 1er septembre 0 h 30 à Casablanca = 31 août 23 h 30 UTC.
        line = self._ship_pallet_at("2026-08-31 23:30:00")
        self.assertNotIn(line, self._august_lines(), "a September exit is listed in August")


@tagged("at_install", "-post_install")
class TestDashboardStockReportFigures(TransactionCase):
    """« Uniquement en stock » liste le stock de l'entrepôt, compté tel qu'il est."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.owner = env["res.partner"].create({"name": "Stock figures owner"})
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Stock figures cat", "TEST_STOCK_FIG")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Stock figures article",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        dimension = env.ref("wms_pallet.pallet_dimension_euro")
        lot = env["stock.lot"].create({"name": "FIG-LOT", "product_id": cls.product.id})
        package = env["stock.package"].create({"name": "FIG-OPENED"})
        env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": env["stock.warehouse"]
                .search([("company_id", "=", env.company.id)], limit=1)
                .lot_stock_id.id,
                "quantity": 3,
                "package_id": package.id,
                "owner_id": cls.owner.id,
            }
        )
        cls.announced, cls.opened = env["wms.pallet"].create(
            [
                {
                    "owner_id": cls.owner.id,
                    "product_id": cls.product.id,
                    "carton_qty": 30,
                    "dimension_id": dimension.id,
                    "lot_line_ids": [
                        (
                            0,
                            0,
                            {"lot_id": lot.id, "carton_qty": 30, "expiry_date": date(2027, 1, 31)},
                        )
                    ],
                },
                {
                    "owner_id": cls.owner.id,
                    "product_id": cls.product.id,
                    "carton_qty": 40,
                    "dimension_id": dimension.id,
                    "package_id": package.id,
                    "lot_line_ids": [
                        (
                            0,
                            0,
                            {"lot_id": lot.id, "carton_qty": 40, "expiry_date": date(2027, 1, 31)},
                        )
                    ],
                },
            ]
        )
        # Annoncée par une liste, jamais reçue : reste en brouillon.
        # Reçue, puis 37 de ses 40 cartons expédiés.
        cls.opened.sudo().write(
            {
                "state": "stored",
                "residual_carton_qty": 3,
                "is_open": True,
                "lot_line_ids": [(1, cls.opened.lot_line_ids.id, {"residual_carton_qty": 3})],
            }
        )
        assert cls.announced.state == "draft"

    def test_palette_annoncee_hors_des_rapports_de_stock(self):
        reports = {
            "pallet": self.env["report.wms_dashboard.report_wms_dashboard_pallet_situation"]
            ._get_pallets(self.owner.id, True),
            "pallet_wizard": self.env["wms.pallet"].search(
                self.env["wms.dashboard.pallet.report.wizard"]
                .create({"owner_ids": [self.owner.id]})
                ._pallet_domain()
            ),
            "month_end": self.env["report.wms_dashboard.report_wms_dashboard_month_end"]
            ._get_lot_lines(self.owner.id, True)
            .pallet_id,
            "dlc": self.env["report.wms_dashboard.report_wms_dashboard_dlc_situation"]
            ._get_lot_lines(self.owner.id, True)
            .pallet_id,
        }
        leaked = [name for name, pallets in reports.items() if self.announced in pallets]
        self.assertFalse(
            leaked, "a pallet never received is listed as in stock by: %s" % leaked
        )
        self.assertIn(self.opened, reports["pallet"])

    def test_situation_palettes_compte_les_cartons_restants(self):
        """Le XLSX « Stock par lot » : une palette entamée de 3 cartons en montre 3."""
        buffer = io.BytesIO()
        workbook = xlsxwriter.Workbook(buffer, {"in_memory": True})
        report = self.env["report.wms_dashboard.report_wms_dashboard_pallet_situation"]
        report.generate_xlsx_report(
            workbook,
            {"owner_id": self.owner.id, "owner_name": "x", "only_in_stock": True},
            self.env["wms.pallet"],
        )
        workbook.close()
        sheet = load_workbook(io.BytesIO(buffer.getvalue())).active
        rows = {
            row[0]: row
            for row in sheet.iter_rows(min_row=4, values_only=True)
            if row[0]
        }
        self.assertEqual(
            rows[self.opened.name][3], 3,
            "the stock report shows the received cartons of an opened pallet",
        )

    def _two_lot_pallet(self):
        """Une palette rangée qui porte deux lots : 10 cartons du premier, 30 du second."""
        first, second = self.env["stock.lot"].create(
            [
                {"name": "FIG-MIX-A", "product_id": self.product.id},
                {"name": "FIG-MIX-B", "product_id": self.product.id},
            ]
        )
        package = self.env["stock.package"].create({"name": "FIG-MIX"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.env["stock.warehouse"]
                .search([("company_id", "=", self.env.company.id)], limit=1)
                .lot_stock_id.id,
                "quantity": 40,
                "package_id": package.id,
                "owner_id": self.owner.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "carton_qty": 40,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": package.id,
                "lot_line_ids": [
                    (0, 0, {"lot_id": lot.id, "carton_qty": qty, "expiry_date": dlc})
                    for lot, qty, dlc in (
                        (first, 10, date(2027, 3, 31)),
                        (second, 30, date(2027, 5, 31)),
                    )
                ],
            }
        )
        pallet.sudo().write({"state": "stored"})
        return pallet

    def test_situation_palettes_une_ligne_par_lot_en_xlsx(self):
        """Une palette de deux lots donne deux lignes : lot, cartons et DLC de chacun."""
        pallet = self._two_lot_pallet()
        buffer = io.BytesIO()
        workbook = xlsxwriter.Workbook(buffer, {"in_memory": True})
        report = self.env["report.wms_dashboard.report_wms_dashboard_pallet_situation"]
        report.generate_xlsx_report(
            workbook,
            {"owner_id": self.owner.id, "owner_name": "x", "only_in_stock": True},
            self.env["wms.pallet"],
        )
        workbook.close()
        sheet = load_workbook(io.BytesIO(buffer.getvalue())).active
        lines = sorted(
            (row[1], row[3], row[5].date())
            for row in sheet.iter_rows(min_row=4, values_only=True)
            if row[0] == pallet.name
        )
        self.assertEqual(
            lines,
            [("FIG-MIX-A", 10, date(2027, 3, 31)), ("FIG-MIX-B", 30, date(2027, 5, 31))],
            "a two-lot pallet must show each lot with its own cartons and DLC",
        )

    def test_situation_palettes_une_ligne_par_lot_en_pdf(self):
        """Le PDF montre aussi chacun des deux lots de la palette."""
        self._two_lot_pallet()
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_dashboard.report_wms_dashboard_pallet_situation",
            [],
            data={"owner_id": self.owner.id, "owner_name": "x", "only_in_stock": True},
        )
        html = html.decode() if isinstance(html, bytes) else html
        self.assertIn("FIG-MIX-A", html)
        self.assertIn(
            "FIG-MIX-B", html, "the second lot of a two-lot pallet is missing from the PDF"
        )
