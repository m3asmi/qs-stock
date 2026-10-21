# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client report: "Inventaire fin de mois" (mensuel) — an owner-scoped,
read-only listing of every ``wms.pallet.lot`` line (UAT-23: "rapport mensuel
cohérent en stock, lots et DLC").

Reading every lot line — not only each pallet's FEFO call lot as "Stock par
lot" does (``wms_dashboard_pallet_report.py``) — is what keeps the month-end
count coherent on a multi-lot pallet: every lot physically present is
listed, not only the one nearest to expiry. DLC is read from
``wms.pallet.lot.expiry_date``, never from ``stock.lot.expiration_date`` (see
``wms_reports.models.stock_picking``). No amount is computed or
recalculated here (Regression 4).
"""
import logging

from odoo import models

_logger = logging.getLogger(__name__)


class WmsDashboardMonthEndReport(models.AbstractModel):
    """QWeb/XLSX report model for the owner-scoped month-end inventory."""

    _name = "report.wms_dashboard.report_wms_dashboard_month_end"
    _inherit = "report.report_xlsx.abstract"
    _description = "Month-End Inventory Report"

    def _month_end_date(self):
        """Jour local de la société, celui qui date le relevé de stock.

        ``date.today()`` rend le jour du serveur (UTC) : une clôture tirée à
        0 h 30 à Casablanca était datée de la veille.
        """
        return self.env["wms.stock.snapshot"]._wms_snapshot_today()

    def _get_lot_lines(self, owner_id, only_in_stock):
        domain = [("owner_id", "=", owner_id)]
        if only_in_stock:
            # Palette reçue et rangée : un brouillon n'est pas en stock.
            domain.append(("pallet_id.state", "=", "stored"))
        return self.env["wms.pallet.lot"].search(
            domain, order="product_id, lot_id, expiry_date"
        )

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
            "month_end_date": self._month_end_date().isoformat(),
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

        sheet = workbook.add_worksheet("Inventaire fin de mois")
        sheet.set_column(0, 0, 40)  # Article
        sheet.set_column(1, 1, 20)  # Lot
        sheet.set_column(2, 2, 15)  # DLC
        sheet.set_column(3, 3, 20)  # Palette
        sheet.set_column(4, 4, 15)  # Cartons
        sheet.set_column(5, 5, 15)  # Cartons restants
        sheet.set_column(6, 6, 30)  # Emplacement

        row = 0
        sheet.write(
            row, 0,
            f"Inventaire fin de mois ({self._month_end_date().isoformat()}) — "
            f"Client: {owner_name}",
            bold,
        )
        row += 2

        headers = [
            "Article", "Lot", "DLC", "Palette",
            "Cartons", "Cartons restants", "Emplacement",
        ]
        for col, header in enumerate(headers):
            sheet.write(row, col, header, bold)
        row += 1

        if not lines:
            sheet.write(row, 0, "Aucun stock pour ce client à la clôture du mois.")
            return

        for line in lines:
            sheet.write(row, 0, line.product_id.display_name)
            sheet.write(row, 1, line.lot_id.name or "")
            if line.expiry_date:
                sheet.write_datetime(row, 2, line.expiry_date, date_fmt)
            sheet.write(row, 3, line.pallet_id.name or "")
            sheet.write(row, 4, line.carton_qty, number_fmt)
            sheet.write(row, 5, line.residual_carton_qty, number_fmt)
            sheet.write(row, 6, line.pallet_id.location_id.complete_name or "")
            row += 1
