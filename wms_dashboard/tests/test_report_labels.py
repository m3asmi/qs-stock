# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""The client reports read as the user's language: a downloaded file carries
the report's name, never the format of its PDF twin, and the period of the
movement report prints in the date format of the language."""
import io

import openpyxl
import xlsxwriter

from odoo.tests.common import TransactionCase

_REPORT_NAMES = (
    "pallet_situation",
    "movement",
    "month_end",
    "expiry_alert",
    "dlc_situation",
)


class TestReportLabels(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_dashboard"], ["fr_FR"], overwrite=True
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client des éditions"})
        cls.data = {
            "owner_id": cls.owner.id,
            "owner_name": cls.owner.name,
            "date_from": "2026-10-01",
            "date_to": "2026-10-22",
            "direction": "both",
        }

    def test_pdf_and_xlsx_actions_share_the_report_name(self):
        """The XLSX download takes the name of the first action of its report:
        both actions carry the report's name, without a format."""
        for name in _REPORT_NAMES:
            pdf = self.env.ref(f"wms_dashboard.action_report_wms_dashboard_{name}")
            xlsx = self.env.ref(f"wms_dashboard.action_report_wms_dashboard_{name}_xlsx")
            found = self.env["ir.actions.report"]._get_report_from_name(xlsx.report_name)
            self.assertEqual(pdf.name, xlsx.name)
            self.assertNotIn("(PDF)", found.name)
            self.assertNotIn("(XLSX)", found.name)
        movement = self.env.ref("wms_dashboard.action_report_wms_dashboard_movement_xlsx")
        self.assertEqual(movement.with_context(lang="fr_FR").name, "Mouvements")

    def test_movement_period_reads_in_the_language_date_format(self):
        report = self.env["report.wms_dashboard.report_wms_dashboard_movement"].with_context(
            lang="fr_FR"
        )
        values = report._get_report_values([], self.data)
        self.assertEqual(
            (values["period_from"], values["period_to"]), ("01/10/2026", "22/10/2026")
        )

        buffer = io.BytesIO()
        workbook = xlsxwriter.Workbook(buffer, {"in_memory": True})
        report.generate_xlsx_report(workbook, self.data, None)
        workbook.close()
        sheet = openpyxl.load_workbook(io.BytesIO(buffer.getvalue())).active
        self.assertEqual(sheet["D1"].value, "Du: 01/10/2026 Au: 22/10/2026")
