# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client report: "Situation DLC" (hebdomadaire / mensuelle) — an owner-scoped,
read-only listing of ``wms.pallet.lot`` lines carrying a known expiry date,
sorted by nearest expiry first.

DLC is read from ``wms.pallet.lot.expiry_date``, never from
``stock.lot.expiration_date`` — the project rule already applied by
``wms_reports`` and ``wms_package_label`` (a lot may sit on several
pallets with different expiry dates in 3PL; the pallet-scoped line is the
single source of truth). No amount is computed or recalculated here
(Regression 4).
"""
import logging

from odoo import models

_logger = logging.getLogger(__name__)


class WmsDashboardDlcReport(models.AbstractModel):
    """QWeb/XLSX report model for the owner-scoped DLC situation."""

    _name = "report.wms_dashboard.report_wms_dashboard_dlc_situation"
    _inherit = "report.report_xlsx.abstract"
    _description = "DLC Situation Report"

    def _get_lot_lines(self, owner_id, only_in_stock):
        domain = [("owner_id", "=", owner_id), ("expiry_date", "!=", False)]
        if only_in_stock:
            # Palette reçue et rangée : un brouillon n'est pas en stock.
            domain.append(("pallet_id.state", "=", "stored"))
        return self.env["wms.pallet.lot"].search(domain, order="expiry_date, lot_id")

    def _get_report_values(self, docids, data=None):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "")
        only_in_stock = bool(data and data.get("only_in_stock"))
        owner = (
            self.env["res.partner"].browse(owner_id)
            if owner_id
            else self.env["res.partner"]
        )
        lines = self._get_lot_lines(owner_id, only_in_stock)
        return {
            "docs": lines,
            "owner": owner,
            "owner_name": owner_name,
            "only_in_stock": only_in_stock,
            "data": data or {},
        }

    def generate_xlsx_report(self, workbook, data, objs):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "Unknown")
        only_in_stock = bool(data and data.get("only_in_stock"))

        lines = self._get_lot_lines(owner_id, only_in_stock)

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0"})
        # Format intégré 14 : la date courte qu'Excel affiche selon la langue
        # du lecteur.
        date_fmt = workbook.add_format({"num_format": 14})

        sheet = workbook.add_worksheet("Situation DLC")
        sheet.set_column(0, 0, 15)  # DLC
        sheet.set_column(1, 1, 20)  # Lot
        sheet.set_column(2, 2, 40)  # Article
        sheet.set_column(3, 3, 20)  # Palette
        sheet.set_column(4, 4, 15)  # Cartons restants
        sheet.set_column(5, 5, 30)  # Emplacement

        row = 0
        sheet.write(row, 0, f"Situation DLC — Client: {owner_name}", bold)
        row += 2

        headers = ["DLC", "Lot", "Article", "Palette", "Cartons restants", "Emplacement"]
        for col, header in enumerate(headers):
            sheet.write(row, col, header, bold)
        row += 1

        if not lines:
            sheet.write(row, 0, "Aucun lot avec DLC pour ce client.")
            return

        for line in lines:
            sheet.write_datetime(row, 0, line.expiry_date, date_fmt)
            sheet.write(row, 1, line.lot_id.name or "")
            sheet.write(row, 2, line.product_id.display_name)
            sheet.write(row, 3, line.pallet_id.name or "")
            sheet.write(row, 4, line.residual_carton_qty, number_fmt)
            sheet.write(row, 5, line.pallet_id.location_id.complete_name or "")
            row += 1
