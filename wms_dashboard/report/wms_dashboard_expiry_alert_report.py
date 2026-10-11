# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client report: "Produits proches péremption, produits périmés" (alerte) — an
owner-scoped, read-only listing of ``wms.pallet.lot`` lines split in two:
already expired, and expiring within the J+7 horizon.

J+7 reuses the horizon of ``wms_stock_snapshot``'s own DLC cron
(``action_run_dlc_alert``) so the two alerts agree on what "soon" means — but
this report reads ``wms.pallet.lot.expiry_date``, never
``stock.lot.expiration_date`` as that cron does (project rule, see
``wms_reports.models.stock_picking``), and it creates no
``mail.activity`` and writes nothing (Regression 4): it is a read-only pull,
the cron is the push side and is untouched (Exclus).
"""
import logging
from datetime import timedelta

from odoo import fields, models

_logger = logging.getLogger(__name__)

_ALERT_HORIZON_DAYS = 7


class WmsDashboardExpiryAlertReport(models.AbstractModel):
    """QWeb/XLSX report model for the owner-scoped expiry alert."""

    _name = "report.wms_dashboard.report_wms_dashboard_expiry_alert"
    _inherit = "report.report_xlsx.abstract"
    _description = "Expiry Alert Report (proche péremption / périmé)"

    def _get_alert_lines(self, owner_id):
        """Return (expired, near_expiry) wms.pallet.lot recordsets, sorted by expiry."""
        today = fields.Date.today()
        horizon = today + timedelta(days=_ALERT_HORIZON_DAYS)
        domain = [
            ("owner_id", "=", owner_id),
            ("expiry_date", "!=", False),
            ("pallet_id.state", "not in", ["shipped", "depleted", "cancelled"]),
        ]
        lines = self.env["wms.pallet.lot"].search(domain, order="expiry_date, lot_id")
        expired = lines.filtered(lambda line: line.expiry_date < today)
        near_expiry = lines.filtered(lambda line: today <= line.expiry_date <= horizon)
        return expired, near_expiry

    def _get_report_values(self, docids, data=None):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "")
        owner = (
            self.env["res.partner"].browse(owner_id)
            if owner_id
            else self.env["res.partner"]
        )
        expired, near_expiry = self._get_alert_lines(owner_id)
        return {
            "docs": expired | near_expiry,
            "expired": expired,
            "near_expiry": near_expiry,
            "owner": owner,
            "owner_name": owner_name,
            "horizon_days": _ALERT_HORIZON_DAYS,
            "data": data or {},
        }

    def _write_alert_section(self, sheet, row, title, lines, bold, number_fmt):
        sheet.write(row, 0, title, bold)
        row += 1
        if not lines:
            sheet.write(row, 0, "Aucune ligne.")
            return row + 2
        for line in lines:
            sheet.write(row, 0, line.expiry_date.isoformat())
            sheet.write(row, 1, line.lot_id.name or "")
            sheet.write(row, 2, line.product_id.display_name)
            sheet.write(row, 3, line.pallet_id.name or "")
            sheet.write(row, 4, line.residual_carton_qty, number_fmt)
            sheet.write(row, 5, line.pallet_id.location_id.complete_name or "")
            row += 1
        return row + 1

    def generate_xlsx_report(self, workbook, data, objs):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "Unknown")

        expired, near_expiry = self._get_alert_lines(owner_id)

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0"})

        sheet = workbook.add_worksheet("Alerte péremption")
        sheet.set_column(0, 0, 15)  # DLC
        sheet.set_column(1, 1, 20)  # Lot
        sheet.set_column(2, 2, 40)  # Article
        sheet.set_column(3, 3, 20)  # Palette
        sheet.set_column(4, 4, 15)  # Cartons restants
        sheet.set_column(5, 5, 30)  # Emplacement

        row = 0
        sheet.write(row, 0, f"Alerte péremption — Client: {owner_name}", bold)
        row += 2

        headers = ["DLC", "Lot", "Article", "Palette", "Cartons restants", "Emplacement"]
        for col, header in enumerate(headers):
            sheet.write(row, col, header, bold)
        row += 1

        row = self._write_alert_section(sheet, row, "Produits périmés", expired, bold, number_fmt)
        self._write_alert_section(
            sheet, row,
            f"Produits proches péremption (J+{_ALERT_HORIZON_DAYS})",
            near_expiry, bold, number_fmt,
        )
