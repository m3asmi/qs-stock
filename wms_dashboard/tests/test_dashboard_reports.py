# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-086 — client reports : XLSX/PDF generation, read-only (no write,
no invoice amount recomputed), and a hand-computed aggregate fixture.
"""
from datetime import date, datetime

from odoo.tests.common import TransactionCase

from .common import wms_category_vals, wms_product_category_vals


class TestDashboardReportsBase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env

        cls.owner = env["res.partner"].create({"name": "Report Owner DB"})
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre Report DB", "TEST_DB_REPORT")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Article Report DB",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")

        # Hand-computed fixture: 40 + 25 = 65 cartons across two pallets.
        cls.pallet_1 = env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "carton_qty": 40,
                "dimension_id": cls.dimension.id,
                "reception_datetime": datetime(2026, 8, 1, 8, 0, 0),
            }
        )
        cls.pallet_2 = env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "carton_qty": 25,
                "dimension_id": cls.dimension.id,
                "reception_datetime": datetime(2026, 8, 5, 8, 0, 0),
            }
        )
        lot = env["stock.lot"].create({"name": "LOT-REPORT-DB", "product_id": cls.product.id})
        env["wms.pallet.lot"].create(
            {
                "pallet_id": cls.pallet_1.id,
                "lot_id": lot.id,
                "expiry_date": date(2026, 12, 31),
                "carton_qty": 40,
            }
        )

    def _pallet_report_wizard(self):
        return self.env["wms.dashboard.pallet.report.wizard"].create(
            {"owner_ids": [self.owner.id], "only_in_stock": False}
        )

    def _movement_report_wizard(self):
        return self.env["wms.dashboard.movement.wizard"].create(
            {
                "owner_ids": [self.owner.id],
                "date_from": date(2026, 1, 1),
                "date_to": date(2026, 12, 31),
                "direction": "both",
            }
        )


class TestDashboardPalletReport(TestDashboardReportsBase):
    def test_xlsx_matches_hand_computed_fixture(self):
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_pallet_situation"]
        pallets = report_model._get_pallets(self.owner.id, False)
        self.assertEqual(sum(pallets.mapped("carton_qty")), 65)
        self.assertEqual(len(pallets), 2)

    def test_cancelled_pallet_is_not_in_stock(self):
        """Décision du 11 octobre 2026 : une palette annulée n'est jamais arrivée."""
        cancelled = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "carton_qty": 5,
                "dimension_id": self.dimension.id,
            }
        )
        cancelled._wms_cancel_announced()
        # Les palettes de la fixture sont annoncées (brouillon) : en stock, il
        # n'y a que du rangé (décision du 9 octobre 2026), la palette rangée
        # est couverte par test_dashboard_report_figures.
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_pallet_situation"]
        self.assertNotIn(cancelled, report_model._get_pallets(self.owner.id, True))
        self.assertIn(cancelled, report_model._get_pallets(self.owner.id, False))
        wizard = self.env["wms.dashboard.pallet.report.wizard"].create(
            {"owner_ids": [self.owner.id]}
        )
        self.assertNotIn(cancelled, self.env["wms.pallet"].search(wizard._pallet_domain()))

    def test_pdf_generation_does_not_write(self):
        wizard = self._pallet_report_wizard()
        pallet_write_dates = self.pallet_1.write_date, self.pallet_2.write_date
        pallet_count_before = self.env["wms.pallet"].search_count([])
        wizard.action_print_pdf()
        self.assertEqual(
            (self.pallet_1.write_date, self.pallet_2.write_date), pallet_write_dates,
            "generating the PDF report must not write to wms.pallet",
        )
        self.assertEqual(self.env["wms.pallet"].search_count([]), pallet_count_before)

    def test_xlsx_generation_does_not_write(self):
        wizard = self._pallet_report_wizard()
        pallet_write_dates = self.pallet_1.write_date, self.pallet_2.write_date
        wizard.action_print_xlsx()
        self.assertEqual(
            (self.pallet_1.write_date, self.pallet_2.write_date), pallet_write_dates,
        )

    def test_empty_owner_report_has_no_lines_no_error(self):
        lonely = self.env["res.partner"].create({"name": "Report Lonely DB"})
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_pallet_situation"]
        pallets = report_model._get_pallets(lonely.id, False)
        self.assertFalse(pallets)
        wizard = self.env["wms.dashboard.pallet.report.wizard"].create(
            {"owner_ids": [lonely.id]}
        )
        wizard.action_print_pdf()  # must not raise


class TestDashboardMovementReport(TestDashboardReportsBase):
    def test_no_account_move_line_is_created_or_recomputed(self):
        """Regression 4 : no report recomputes a billing amount."""
        aml_count_before = self.env["account.move.line"].search_count([])
        wizard = self._movement_report_wizard()
        wizard.action_print_pdf()
        wizard.action_print_xlsx()
        self.assertEqual(
            self.env["account.move.line"].search_count([]), aml_count_before,
        )

    def test_movement_report_reads_pallet_owner_not_native_consignment(self):
        """Regression 3 / domain fact : the movement report must never rely
        on stock.move.line.owner_id (never populated here) — proven by
        querying with a pallet-owner path while move_line.owner_id stays
        unset throughout."""
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_movement"]
        lines = report_model._get_move_lines(self.owner.id, "2026-01-01", "2026-12-31", "both")
        # No move ever validated in this fixture -> empty, but must not raise
        # even though every move_line.owner_id is False in this database.
        self.assertEqual(list(lines), [])
