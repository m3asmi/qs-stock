# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client report: "Produits proches péremption, produits périmés" (alerte) — an
owner-scoped, read-only listing of ``wms.pallet.lot`` lines split in two:
already expired, and expiring strictly before the DLC alert threshold day.

The lines come from ``wms.stock.snapshot._dlc_alert_lines``, the selection of
the DLC cron (``action_run_dlc_alert``), with the threshold set in the
Inventory settings: the report and the cron list the same lots. It reads
``wms.pallet.lot.expiry_date``, never ``stock.lot.expiration_date`` (project
rule, see ``wms_reports.models.stock_picking``), and it creates no
``mail.activity`` and writes nothing (Regression 4): it is a read-only pull,
the cron is the push side.
"""
import logging

from odoo import models

_logger = logging.getLogger(__name__)


class WmsDashboardExpiryAlertReport(models.AbstractModel):
    """QWeb/XLSX report model for the owner-scoped expiry alert."""

    _name = "report.wms_dashboard.report_wms_dashboard_expiry_alert"
    _inherit = ["report.report_xlsx.abstract", "wms.report.owner.filter"]
    _description = "Expiry Alert Report (proche péremption / périmé)"

    def _alert_days(self):
        return self.env["wms.stock.snapshot"]._dlc_alert_days()

    def _get_alert_lines(self, owner_ids):
        """Return (expired, near_expiry) wms.pallet.lot recordsets, sorted by expiry."""
        # Le jour local qui borne l'horizon de l'alerte, pas le jour UTC du
        # serveur : à 0 h 30 à Casablanca, un lot périmé la veille l'est déjà.
        today = self.env["wms.stock.snapshot"]._wms_snapshot_today()
        lines = self.env["wms.stock.snapshot"]._dlc_alert_lines(
            [
                self._wms_owner_domain_term("owner_id", owner_ids),
                ("pallet_id.company_id", "=", self.env.company.id),
            ]
        )
        expired = lines.filtered(lambda line: line.expiry_date < today)
        return expired, lines - expired

    def _get_report_values(self, docids, data=None):
        owner_values = self._wms_owner_values(data)
        expired, near_expiry = self._get_alert_lines(owner_values["owner_ids"])
        return {
            **owner_values,
            "docs": expired | near_expiry,
            "expired": expired,
            "near_expiry": near_expiry,
            "show_owner": self._wms_show_owner((expired | near_expiry).owner_id),
            "horizon_days": self._alert_days(),
            "data": data or {},
        }

    def _write_alert_section(
        self, sheet, row, title, lines, bold, number_fmt, date_fmt, offset=0
    ):
        sheet.write(row, 0, title, bold)
        row += 1
        if not lines:
            sheet.write(row, 0, "Aucune ligne.")
            return row + 2
        for line in lines:
            if offset:
                self._wms_xlsx_owner_cell(sheet, row, line.owner_id.name)
            sheet.write_datetime(row, offset, line.expiry_date, date_fmt)
            sheet.write(row, offset + 1, line.lot_id.name or "")
            sheet.write(row, offset + 2, line.product_id.display_name)
            sheet.write(row, offset + 3, line.pallet_id.name or "")
            sheet.write(row, offset + 4, line.residual_carton_qty, number_fmt)
            sheet.write(row, offset + 5, line.pallet_id.location_id.complete_name or "")
            row += 1
        return row + 1

    def generate_xlsx_report(self, workbook, data, objs):
        owner_values = self._wms_owner_values(data)

        expired, near_expiry = self._get_alert_lines(owner_values["owner_ids"])
        show_owner = self._wms_show_owner((expired | near_expiry).owner_id)

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0"})
        # Format intégré 14 : la date courte qu'Excel affiche selon la langue
        # du lecteur.
        date_fmt = workbook.add_format({"num_format": 14})

        sheet = workbook.add_worksheet("Alerte péremption")
        # Les critères choisis, en tête : clients (ou tous), horizon de l'alerte.
        row = 0
        sheet.write(
            row, 0,
            f"Alerte péremption — {owner_values['owner_title']} : {owner_values['owner_label']}",
            bold,
        )
        row += 2

        offset = self._wms_xlsx_header(
            sheet, bold, row,
            ["DLC", "Lot", "Article", "Palette", "Cartons restants", "Emplacement"],
            [15, 20, 40, 20, 15, 30], show_owner,
        )
        row += 1

        row = self._write_alert_section(
            sheet, row, "Produits périmés", expired, bold, number_fmt, date_fmt, offset
        )
        self._write_alert_section(
            sheet, row,
            f"Produits proches péremption (J+{self._alert_days()})",
            near_expiry, bold, number_fmt, date_fmt, offset,
        )
