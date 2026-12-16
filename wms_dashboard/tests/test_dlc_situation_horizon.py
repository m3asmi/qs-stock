# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""The "Situation DLC" lists the lots whose expiry falls within a horizon of
calendar months from a reference day, expired lots first, for the clients
chosen (all when none)."""
import io
from datetime import date, datetime

import openpyxl

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase

from .common import wms_category_vals, wms_product_category_vals

DLC = "report.wms_dashboard.report_wms_dashboard_dlc_situation"
DLC_NAME = "wms_dashboard.report_wms_dashboard_dlc_situation"
REFERENCE = date(2026, 1, 15)


class TestDlcSituationHorizon(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.owner_a = env["res.partner"].create({"name": "Client DLC A"})
        cls.owner_b = env["res.partner"].create({"name": "=Client DLC B"})
        cls.category = category = env["wms.zone.category"].create(
            wms_category_vals(env, "Chambre DLC", "TEST_DLC_HORIZON")
        )
        cls.product = env["product.product"].create(
            {
                "name": "Article DLC",
                "default_code": "ART-DLC",
                "is_storable": True,
                **wms_product_category_vals(env, category),
            }
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")
        cls.lots = {}

    def _line(
        self, owner, name, expiry, production=False, company=None, location=None
    ):
        package = False
        if location:
            package = self.env["stock.package"].create({"name": "PACK-%s" % name})
            self.env["stock.quant"].create(
                {
                    "product_id": self.product.id,
                    "location_id": location.id,
                    "quantity": 10.0,
                    "package_id": package.id,
                }
            )
        pallet = self.env["wms.pallet"].create(
            {
                "package_id": package.id if package else False,
                "sanitary_category_id": self.category.id,
                "owner_id": owner.id,
                "product_id": self.product.id,
                "carton_qty": 10,
                "dimension_id": self.dimension.id,
                "production_date": production,
            }
        )
        if company:
            pallet.sudo().company_id = company
        lot = self.env["stock.lot"].create({"name": name, "product_id": self.product.id})
        return self.env["wms.pallet.lot"].create(
            {
                "pallet_id": pallet.id,
                "lot_id": lot.id,
                "expiry_date": expiry,
                "carton_qty": 10,
            }
        )

    def _data(self, owners, **extra):
        return {
            "owner_ids": owners.ids,
            "reference_date": "2026-01-15",
            "horizon_months": 3,
            "only_in_stock": False,
            **extra,
        }

    def _lot_names(self, owners, **extra):
        data = self._data(owners, **extra)
        values = self.env[DLC]._get_report_values([], data)
        return [row["lot"] for row in values["rows"]]

    def _sheet(self, data):
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(DLC_NAME, [], data)
        sheet = openpyxl.load_workbook(io.BytesIO(content)).active
        return [[cell.value for cell in row] for row in sheet.iter_rows()]

    def test_horizon_keeps_two_months_drops_four_expired_first(self):
        self._line(self.owner_a, "H-EXPIRED", date(2025, 12, 20))
        self._line(self.owner_a, "H-PLUS2", date(2026, 3, 15))
        self._line(self.owner_a, "H-PLUS4", date(2026, 5, 15))
        self._line(self.owner_a, "H-SOON", date(2026, 1, 20))
        self.assertEqual(
            self._lot_names(self.owner_a), ["H-EXPIRED", "H-SOON", "H-PLUS2"]
        )

    def test_horizon_counts_calendar_months(self):
        self._line(self.owner_a, "H-LAST", date(2026, 4, 15))
        self._line(self.owner_a, "H-NEXT", date(2026, 4, 16))
        self.assertEqual(self._lot_names(self.owner_a), ["H-LAST"])
        # Fin de mois : 31 janvier + 1 mois = 28 février.
        self._line(self.owner_a, "H-FEB28", date(2026, 2, 28))
        self._line(self.owner_a, "H-MAR01", date(2026, 3, 1))
        data = self._data(self.owner_a, reference_date="2026-01-31", horizon_months=1)
        rows = self.env[DLC]._get_report_values([], data)["rows"]
        self.assertEqual([row["lot"] for row in rows], ["H-FEB28"])

    def test_horizon_zero_means_up_to_the_reference_day(self):
        self._line(self.owner_a, "H-EXPIRED", date(2026, 1, 14))
        self._line(self.owner_a, "H-TODAY", date(2026, 1, 15))
        self._line(self.owner_a, "H-TOMORROW", date(2026, 1, 16))
        self.assertEqual(
            self._lot_names(self.owner_a, horizon_months=0), ["H-EXPIRED", "H-TODAY"]
        )
        # Seule une valeur absente prend le défaut de 3 mois.
        data = self._data(self.owner_a)
        del data["horizon_months"]
        rows = self.env[DLC]._get_report_values([], data)["rows"]
        self.assertEqual([row["lot"] for row in rows], ["H-EXPIRED", "H-TODAY", "H-TOMORROW"])

    def test_wizard_horizon_cannot_be_negative(self):
        wizard = self.env["wms.dashboard.dlc.wizard"].create({"horizon_months": 0})
        self.assertEqual(wizard._report_data()["horizon_months"], 0)
        with self.assertRaises(ValidationError):
            wizard.horizon_months = -1

    def test_days_left_is_negative_when_expired(self):
        self._line(self.owner_a, "H-EXPIRED", date(2025, 12, 20))
        self._line(self.owner_a, "H-PLUS2", date(2026, 3, 15))
        data = self._data(self.owner_a)
        rows = {
            row["lot"]: row
            for row in self.env[DLC]._get_report_values([], data)["rows"]
        }
        self.assertEqual(rows["H-EXPIRED"]["days_left"], -26)
        self.assertEqual(rows["H-PLUS2"]["days_left"], 59)

    def test_reference_date_defaults_to_the_local_day(self):
        # Kiritimati (UTC+14) et Pago Pago (UTC-11) ne sont jamais le même jour.
        days = {
            tz: self.env[DLC].with_context(tz=tz)._reference_date(False)
            for tz in ("Pacific/Kiritimati", "Pacific/Pago_Pago")
        }
        for tz, day in days.items():
            self.assertEqual(
                day, fields.Date.context_today(self.env[DLC].with_context(tz=tz))
            )
        self.assertNotEqual(*days.values())

    def test_empty_owners_means_all_clients_of_the_company(self):
        self._line(self.owner_a, "H-A", date(2026, 2, 1))
        self._line(self.owner_b, "H-B", date(2026, 2, 2))
        other = self.env["res.company"].create({"name": "Autre société DLC"})
        self._line(self.owner_a, "H-OTHER-CO", date(2026, 2, 3), company=other)
        names = self._lot_names(self.env["res.partner"])
        self.assertIn("H-A", names)
        self.assertIn("H-B", names)
        self.assertNotIn("H-OTHER-CO", names)
        self.assertEqual(self._lot_names(self.owner_a).count("H-B"), 0)
        self.assertEqual(self._lot_names(self.owner_a | self.owner_b).count("H-B"), 1)

    def test_older_caller_sending_owner_id_still_works(self):
        self._line(self.owner_a, "H-A", date(2026, 2, 1))
        self._line(self.owner_b, "H-B", date(2026, 2, 2))
        wizard = self.env["wms.dashboard.dlc.wizard"].create(
            {"owner_id": self.owner_a.id, "only_in_stock": False}
        )
        self.assertEqual(wizard.owner_ids, self.owner_a)
        report = self.env[DLC]
        lines = report._get_lot_lines(self.owner_a.id, False)
        self.assertNotIn("H-B", lines.lot_id.mapped("name"))

    def test_production_date_shown_and_empty_when_absent(self):
        self._line(self.owner_a, "H-MADE", date(2026, 2, 1), production=date(2025, 11, 3))
        self._line(self.owner_a, "H-NODATE", date(2026, 2, 2))
        rows = {
            row["lot"]: row
            for row in self.env[DLC]._get_report_values([], self._data(self.owner_a))["rows"]
        }
        self.assertEqual(rows["H-MADE"]["production_date"], date(2025, 11, 3))
        self.assertFalse(rows["H-NODATE"]["production_date"])
        sheet = self._sheet(self._data(self.owner_a))
        by_lot = {line[3]: line for line in sheet if line[3]}
        self.assertEqual(by_lot["H-MADE"][8], datetime(2025, 11, 3))
        self.assertIsNone(by_lot["H-NODATE"][8])
        self.assertEqual(by_lot["H-MADE"][1], "ART-DLC")

    def test_pallet_reference_after_the_lot_in_pdf_and_xlsx(self):
        line = self._line(self.owner_a, "H-PAL", date(2026, 2, 1))
        data = self._data(self.owner_a)
        rows = self.env[DLC]._get_report_values([], data)["rows"]
        self.assertEqual(rows[0]["pallet"], line.pallet_id.name)
        self.assertTrue(rows[0]["pallet"])
        sheet = self._sheet(data)
        header = next(r for r in sheet if r[3] == "Lot")
        self.assertEqual(header[4], "Palette")
        by_lot = {r[3]: r for r in sheet if r[3]}
        self.assertEqual(by_lot["H-PAL"][4], line.pallet_id.name)
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(DLC_NAME, [], data=data)
        self.assertIn(line.pallet_id.name, html.decode())

    def test_chamber_is_the_physical_chamber_not_the_sanitary_category(self):
        Location = self.env["stock.location"]
        plain = Location.create(
            {
                "name": "Emplacement sans chambre",
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
            }
        )
        line = self._line(
            self.owner_a, "H-NOCH", date(2026, 2, 1), location=plain
        )
        # Whatever the installed modules, the column is never the sanitary category.
        self.assertTrue(line.pallet_id.sanitary_category_id)
        row = self.env[DLC]._get_report_values([], self._data(self.owner_a))["rows"][0]
        self.assertNotEqual(row["chamber"], line.pallet_id.sanitary_category_id.name)
        if "wms_chamber_id" not in Location._fields:
            self.assertEqual(row["chamber"], "")
            self.skipTest("wms_warehouse_plan is not installed: no chamber to read")
        chamber = Location.create(
            {
                "name": "Salle froide X",
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "CX",
                "wms_chamber_type": "preparation",
            }
        )
        position = Location.create(
            {
                "name": "Position X1",
                "usage": "internal",
                "location_id": chamber.id,
            }
        )
        self._line(self.owner_a, "H-CH", date(2026, 2, 2), location=position)
        rows = {
            r["lot"]: r
            for r in self.env[DLC]._get_report_values([], self._data(self.owner_a))["rows"]
        }
        self.assertEqual(rows["H-CH"]["chamber"], "Salle froide X")
        self.assertEqual(rows["H-NOCH"]["chamber"], "")
        sheet = self._sheet(self._data(self.owner_a))
        by_lot = {r[3]: r for r in sheet if r[3]}
        self.assertEqual(by_lot["H-CH"][6], "Salle froide X")

    def test_criteria_printed_in_pdf_and_xlsx(self):
        self._line(self.owner_a, "H-A", date(2026, 2, 1))
        data = self._data(self.owner_a | self.owner_b)
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(DLC_NAME, [], data=data)
        html = html.decode()
        self.assertIn("Horizon", html)
        self.assertIn("Client DLC A", html)
        head = " ".join(str(v) for row in self._sheet(data)[:3] for v in row if v)
        self.assertIn("Client DLC A", head)
        self.assertIn("3 mois", head)
        self.assertIn("2026", head)
        all_clients = self._sheet(self._data(self.env["res.partner"]))
        self.assertIn("Tous les clients", str(all_clients[0][0]))

    def test_empty_message_does_not_name_a_client(self):
        data = self._data(self.owner_a)
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(DLC_NAME, [], data=data)
        self.assertNotIn("pour ce client", html.decode())
        self.assertNotIn("pour ce client", str(self._sheet(data)))

    def test_client_name_written_as_text_not_formula(self):
        self._line(self.owner_b, "H-B", date(2026, 2, 2))
        content, _fmt = self.env["ir.actions.report"]._render_xlsx(
            DLC_NAME, [], self._data(self.owner_b)
        )
        sheet = openpyxl.load_workbook(io.BytesIO(content)).active
        cell = next(c for row in sheet.iter_rows() for c in row if c.value == "=Client DLC B")
        self.assertEqual(cell.data_type, "s")
