# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""TASK-086 gap-closing — the three client reports missing from
``wms_dashboard`` ("Inventaire fin de mois", "Situation DLC", "Produits
proches péremption / produits périmés"), plus a coverage test proving all
eight client report rows now resolve to an ``ir.actions.report`` pair.

Owner isolation is checked directly on each new report's data-fetch method
(same style as ``test_dashboard_reports.py``'s
``test_movement_report_reads_pallet_owner_not_native_consignment``) — these
reports are staff-only (stock.group_stock_user), not portal-exposed, so the
portal record-rule scenario (FLOW-096) stays entirely inside
``test_dashboard_portal_isolation.py``.
"""
import io
from datetime import datetime, timedelta

import openpyxl

from odoo import fields
from odoo.tests.common import TransactionCase

from .common import wms_category_vals, wms_product_category_vals

# The 8 rows of the client report table. Several rows share one underlying report
# model (documented by that model's own docstring) — the topic count, not
# the raw ir.actions.report row count, is what must equal 8.
_TOPIC_REPORT_NAMES = {
    "Situation stock": "wms_dashboard.report_wms_dashboard_pallet_situation",
    "Inventaire fin de mois": "wms_dashboard.report_wms_dashboard_month_end",
    "Situation DLC": "wms_dashboard.report_wms_dashboard_dlc_situation",
    "Produits proches péremption, produits périmés": (
        "wms_dashboard.report_wms_dashboard_expiry_alert"
    ),
    "Entrées du mois, Sorties du mois": "wms_dashboard.report_wms_dashboard_movement",
    "Mouvements": "wms_dashboard.report_wms_dashboard_movement",
    "Palettes / cartons": "wms_dashboard.report_wms_dashboard_pallet_situation",
    "Stock par lot": "wms_dashboard.report_wms_dashboard_pallet_situation",
}


class TestDashboardClientReportCoverage(TransactionCase):
    def test_eight_topics_have_pdf_and_xlsx_actions(self):
        self.assertEqual(
            len(_TOPIC_REPORT_NAMES), 8, "exactly eight client reports"
        )
        report_model = self.env["ir.actions.report"]
        for topic, report_name in _TOPIC_REPORT_NAMES.items():
            pdf_action = report_model.search(
                [("report_name", "=", report_name), ("report_type", "=", "qweb-pdf")]
            )
            xlsx_action = report_model.search(
                [("report_name", "=", report_name), ("report_type", "=", "xlsx")]
            )
            self.assertTrue(pdf_action, f"{topic}: no qweb-pdf ir.actions.report found")
            self.assertTrue(xlsx_action, f"{topic}: no xlsx ir.actions.report found")


class TestDashboardClientReportsBase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env

        cls.owner_a = env["res.partner"].create({"name": "Client Reports A"})
        cls.owner_b = env["res.partner"].create({"name": "Client Reports B"})
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre Reports Client", "TEST_CLIENT_REPORTS")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Article Reports Client",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")

        cls.today = fields.Date.today()
        cls.expired_date = cls.today - timedelta(days=5)
        cls.near_date = cls.today + timedelta(days=3)
        cls.far_date = cls.today + timedelta(days=60)

        cls.pallet_a = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_a.id,
                "product_id": cls.product.id,
                "carton_qty": 30,
                "dimension_id": cls.dimension.id,
            }
        )
        cls.pallet_b = env["wms.pallet"].create(
            {
                "owner_id": cls.owner_b.id,
                "product_id": cls.product.id,
                "carton_qty": 999,
                "dimension_id": cls.dimension.id,
            }
        )
        # The DLC alert only lists stored pallets, and a stored pallet takes
        # its position from its package (``_check_stored_has_location``).
        location = env.ref("stock.stock_location_stock")
        for pallet in (cls.pallet_a, cls.pallet_b):
            pallet.package_id = env["stock.package"].create(
                {"name": "PAL-%s" % pallet.name, "location_id": location.id}
            )
            pallet.state = "stored"

        cls.lot_expired = env["stock.lot"].create(
            {"name": "LOT-CLIENT-EXPIRED", "product_id": cls.product.id}
        )
        cls.lot_near = env["stock.lot"].create(
            {"name": "LOT-CLIENT-NEAR", "product_id": cls.product.id}
        )
        cls.lot_far = env["stock.lot"].create(
            {"name": "LOT-CLIENT-FAR", "product_id": cls.product.id}
        )
        cls.lot_b = env["stock.lot"].create(
            {"name": "LOT-CLIENT-B", "product_id": cls.product.id}
        )

        env["wms.pallet.lot"].create(
            [
                {
                    "pallet_id": cls.pallet_a.id,
                    "lot_id": cls.lot_expired.id,
                    "expiry_date": cls.expired_date,
                    "carton_qty": 10,
                },
                {
                    "pallet_id": cls.pallet_a.id,
                    "lot_id": cls.lot_near.id,
                    "expiry_date": cls.near_date,
                    "carton_qty": 10,
                },
                {
                    "pallet_id": cls.pallet_a.id,
                    "lot_id": cls.lot_far.id,
                    "expiry_date": cls.far_date,
                    "carton_qty": 10,
                },
            ]
        )
        env["wms.pallet.lot"].create(
            {
                "pallet_id": cls.pallet_b.id,
                "lot_id": cls.lot_b.id,
                "expiry_date": cls.near_date,
                "carton_qty": 999,
            }
        )


class TestDashboardClientReportsOwnerIsolation(TestDashboardClientReportsBase):
    def test_month_end_excludes_other_owner(self):
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_month_end"]
        lines = report_model._get_lot_lines(self.owner_a.id, False)
        self.assertIn(self.lot_near.id, lines.mapped("lot_id").ids)
        self.assertNotIn(self.lot_b.id, lines.mapped("lot_id").ids)
        self.assertNotIn(self.owner_b.id, lines.mapped("owner_id").ids)

    def test_dlc_situation_excludes_other_owner(self):
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_dlc_situation"]
        lines = report_model._get_lot_lines(self.owner_a.id, False)
        self.assertNotIn(self.lot_b.id, lines.mapped("lot_id").ids)
        self.assertNotIn(self.owner_b.id, lines.mapped("owner_id").ids)

    def test_expiry_alert_excludes_other_owner(self):
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_expiry_alert"]
        expired, near_expiry = report_model._get_alert_lines(self.owner_a.id)
        all_lines = expired | near_expiry
        self.assertNotIn(self.lot_b.id, all_lines.mapped("lot_id").ids)
        self.assertNotIn(self.owner_b.id, all_lines.mapped("owner_id").ids)

    def test_lonely_owner_report_has_no_lines_no_error(self):
        lonely = self.env["res.partner"].create({"name": "Client Reports Lonely"})
        month_end = self.env["report.wms_dashboard.report_wms_dashboard_month_end"]
        self.assertFalse(month_end._get_lot_lines(lonely.id, False))
        dlc = self.env["report.wms_dashboard.report_wms_dashboard_dlc_situation"]
        self.assertFalse(dlc._get_lot_lines(lonely.id, False))
        alert = self.env["report.wms_dashboard.report_wms_dashboard_expiry_alert"]
        expired, near_expiry = alert._get_alert_lines(lonely.id)
        self.assertFalse(expired)
        self.assertFalse(near_expiry)


class TestDashboardExpiryAlertSeparation(TestDashboardClientReportsBase):
    def test_expiry_alert_separates_expired_from_near(self):
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_expiry_alert"]
        expired, near_expiry = report_model._get_alert_lines(self.owner_a.id)

        self.assertIn(self.lot_expired.id, expired.mapped("lot_id").ids)
        self.assertIn(self.lot_near.id, near_expiry.mapped("lot_id").ids)
        self.assertNotIn(self.lot_expired.id, near_expiry.mapped("lot_id").ids)
        self.assertNotIn(self.lot_near.id, expired.mapped("lot_id").ids)
        # Beyond the J+7 horizon: neither expired nor "proche péremption".
        far_ids = (expired | near_expiry).mapped("lot_id").ids
        self.assertNotIn(self.lot_far.id, far_ids)

    def test_expiry_alert_stops_before_the_threshold_day(self):
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_stock_snapshot.dlc_alert_days", "7"
        )
        today = self.env["wms.stock.snapshot"]._wms_snapshot_today()
        lines = self.env["wms.pallet.lot"].search(
            [("lot_id", "in", (self.lot_near | self.lot_far).ids)]
        )
        for line in lines:
            line.expiry_date = today + timedelta(
                days=6 if line.lot_id == self.lot_near else 7
            )

        report = self.env["report.wms_dashboard.report_wms_dashboard_expiry_alert"]
        expired, near_expiry = report._get_alert_lines(self.owner_a.id)
        self.assertIn(self.lot_expired, expired.lot_id)
        self.assertIn(self.lot_near, near_expiry.lot_id)
        self.assertNotIn(self.lot_far, (expired | near_expiry).lot_id)


class TestDashboardExpiryAlertMatchesCron(TestDashboardClientReportsBase):
    """The report and the DLC cron of wms_stock_snapshot list the same lots."""

    def _report_lots(self):
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_expiry_alert"]
        expired, near_expiry = report_model._get_alert_lines(self.owner_a.id)
        return (expired | near_expiry).lot_id

    def _cron_lots(self):
        snapshot = self.env["wms.stock.snapshot"]
        snapshot.action_run_dlc_alert()
        activities = self.env["mail.activity"].search(
            [
                ("res_model", "=", "stock.lot"),
                ("activity_type_id", "=", snapshot._dlc_alert_type().id),
            ]
        )
        lots = self.env["stock.lot"].browse(activities.mapped("res_id"))
        return lots.filtered(lambda lot: lot in (self.lot_expired | self.lot_near | self.lot_far))

    def test_report_and_cron_list_the_same_lots(self):
        params = self.env["ir.config_parameter"].sudo()
        for days, expected in (
            ("7", self.lot_expired | self.lot_near),
            ("90", self.lot_expired | self.lot_near | self.lot_far),
        ):
            with self.subTest(days=days):
                params.set_str("wms_stock_snapshot.dlc_alert_days", days)
                self.assertEqual(self._report_lots(), expected)
                self.assertEqual(self._cron_lots(), expected)

    def test_report_horizon_follows_the_setting(self):
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_stock_snapshot.dlc_alert_days", "90"
        )
        report_model = self.env["report.wms_dashboard.report_wms_dashboard_expiry_alert"]
        values = report_model._get_report_values([], {"owner_id": self.owner_a.id})
        self.assertEqual(values["horizon_days"], 90)
        self.assertIn(self.lot_far, values["near_expiry"].lot_id)


class TestDashboardClientReportsRenderReadOnly(TestDashboardClientReportsBase):
    def _render_html(self, report_name, wizard, data):
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            report_name, wizard.ids, data=data,
        )
        return html

    def _render_xlsx(self, report_name, wizard, data):
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(
            report_name, wizard.ids, data,
        )
        return content

    def _assert_no_stock_side_effect(self, pallet_count_before, lot_count_before):
        self.assertEqual(self.env["wms.pallet"].search_count([]), pallet_count_before)
        self.assertEqual(self.env["wms.pallet.lot"].search_count([]), lot_count_before)

    def test_month_end_renders_pdf_and_xlsx_read_only(self):
        wizard = self.env["wms.dashboard.month.end.wizard"].create(
            {"owner_ids": [self.owner_a.id], "only_in_stock": False}
        )
        data = wizard._report_data()
        pallet_count = self.env["wms.pallet"].search_count([])
        lot_count = self.env["wms.pallet.lot"].search_count([])
        html = self._render_html("wms_dashboard.report_wms_dashboard_month_end", wizard, data)
        xlsx = self._render_xlsx("wms_dashboard.report_wms_dashboard_month_end", wizard, data)
        self.assertTrue(html, "month-end PDF render returned empty HTML")
        self.assertTrue(xlsx, "month-end XLSX render returned empty content")
        self._assert_no_stock_side_effect(pallet_count, lot_count)

    def test_dlc_situation_renders_pdf_and_xlsx_read_only(self):
        wizard = self.env["wms.dashboard.dlc.wizard"].create(
            {"owner_id": self.owner_a.id, "only_in_stock": False}
        )
        data = wizard._report_data()
        pallet_count = self.env["wms.pallet"].search_count([])
        lot_count = self.env["wms.pallet.lot"].search_count([])
        html = self._render_html(
            "wms_dashboard.report_wms_dashboard_dlc_situation", wizard, data
        )
        xlsx = self._render_xlsx(
            "wms_dashboard.report_wms_dashboard_dlc_situation", wizard, data
        )
        self.assertTrue(html, "DLC PDF render returned empty HTML")
        self.assertTrue(xlsx, "DLC XLSX render returned empty content")
        self._assert_no_stock_side_effect(pallet_count, lot_count)

    def test_expiry_alert_renders_pdf_and_xlsx_read_only(self):
        wizard = self.env["wms.dashboard.expiry.alert.wizard"].create(
            {"owner_ids": [self.owner_a.id]}
        )
        data = wizard._report_data()
        pallet_count = self.env["wms.pallet"].search_count([])
        lot_count = self.env["wms.pallet.lot"].search_count([])
        html = self._render_html(
            "wms_dashboard.report_wms_dashboard_expiry_alert", wizard, data
        )
        xlsx = self._render_xlsx(
            "wms_dashboard.report_wms_dashboard_expiry_alert", wizard, data
        )
        self.assertTrue(html, "expiry alert PDF render returned empty HTML")
        self.assertTrue(xlsx, "expiry alert XLSX render returned empty content")
        self._assert_no_stock_side_effect(pallet_count, lot_count)

    def test_expiry_dates_read_in_the_user_language(self):
        """Une DLC remise au client s'écrit dans sa langue, jamais en ISO."""
        self.env["res.lang"]._activate_lang("fr_FR")
        reports = self.env["ir.actions.report"].with_context(lang="fr_FR")
        data = {
            "owner_id": self.owner_a.id,
            "owner_name": self.owner_a.name,
            "only_in_stock": False,
        }
        expected = {
            "wms_dashboard.report_wms_dashboard_expiry_alert": (
                self.expired_date,
                self.near_date,
            ),
            "wms_dashboard.report_wms_dashboard_dlc_situation": (
                self.expired_date,
                self.near_date,
                self.far_date,
            ),
            "wms_dashboard.report_wms_dashboard_month_end": (
                self.expired_date,
                self.near_date,
                self.far_date,
            ),
            "wms_dashboard.report_wms_dashboard_pallet_situation": (
                self.pallet_a.expiry_date,
            ),
        }
        for report_name, dates in expected.items():
            with self.subTest(report=report_name):
                html, _mime = reports._render_qweb_html(report_name, [], data=data)
                html = html.decode()
                for day in dates:
                    self.assertIn(day.strftime("%d/%m/%Y"), html)
                for day in (self.expired_date, self.near_date, self.far_date):
                    self.assertNotIn(day.isoformat(), html)

    def test_xlsx_expiry_dates_are_excel_dates(self):
        """Une DLC est une vraie date Excel, que le tableur affiche dans sa langue."""
        data = {
            "owner_id": self.owner_a.id,
            "owner_name": self.owner_a.name,
            "only_in_stock": False,
        }
        expected = {
            "wms_dashboard.report_wms_dashboard_expiry_alert": self.near_date,
            "wms_dashboard.report_wms_dashboard_dlc_situation": self.near_date,
            "wms_dashboard.report_wms_dashboard_month_end": self.near_date,
            "wms_dashboard.report_wms_dashboard_pallet_situation": (
                self.pallet_a.expiry_date
            ),
        }
        isos = {
            day.isoformat() for day in (self.expired_date, self.near_date, self.far_date)
        }
        for report_name, day in expected.items():
            with self.subTest(report=report_name):
                content, _fmt = self.env["ir.actions.report"]._render_xlsx(
                    report_name, [], data
                )
                sheet = openpyxl.load_workbook(io.BytesIO(content)).active
                values = [cell.value for row in sheet.iter_rows() for cell in row]
                dates = {
                    value.date() for value in values if isinstance(value, datetime)
                }
                self.assertIn(day, dates)
                self.assertFalse(isos & {v for v in values if isinstance(v, str)})

    def test_no_account_move_line_created_by_any_new_report(self):
        """Regression 4 : no report recomputes a billing amount."""
        aml_count_before = self.env["account.move.line"].search_count([])
        for model_name, vals in (
            ("wms.dashboard.month.end.wizard", {"owner_ids": [self.owner_a.id]}),
            ("wms.dashboard.dlc.wizard", {"owner_id": self.owner_a.id}),
            ("wms.dashboard.expiry.alert.wizard", {"owner_ids": [self.owner_a.id]}),
        ):
            wizard = self.env[model_name].create(vals)
            wizard.action_print_pdf()
            wizard.action_print_xlsx()
        self.assertEqual(
            self.env["account.move.line"].search_count([]), aml_count_before,
        )
