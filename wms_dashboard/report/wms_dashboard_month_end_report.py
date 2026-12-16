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
    _inherit = ["report.report_xlsx.abstract", "wms.report.owner.filter"]
    _description = "Month-End Inventory Report"

    def _month_end_date(self):
        """Jour local de la société, celui qui date le relevé de stock.

        ``date.today()`` rend le jour du serveur (UTC) : une clôture tirée à
        0 h 30 à Casablanca était datée de la veille.
        """
        return self.env["wms.stock.snapshot"]._wms_snapshot_today()

    def _get_lot_lines(self, owner_ids, only_in_stock):
        # Aucun client choisi : tous les clients de la société courante.
        domain = [
            self._wms_owner_domain_term("owner_id", owner_ids),
            ("pallet_id.company_id", "=", self.env.company.id),
        ]
        if only_in_stock:
            # Palette reçue et rangée : un brouillon n'est pas en stock.
            domain.append(("pallet_id.state", "=", "stored"))
        return self.env["wms.pallet.lot"].search(
            domain, order="product_id, lot_id, expiry_date"
        )

    def _get_report_values(self, docids, data=None):
        owner_values = self._wms_owner_values(data)
        only_in_stock = bool(data and data.get("only_in_stock"))
        lines = self._get_lot_lines(owner_values["owner_ids"], only_in_stock)
        return {
            **owner_values,
            "docs": lines,
            "show_owner": self._wms_show_owner(lines.owner_id),
            "only_in_stock": only_in_stock,
            "month_end_date": self._month_end_date().isoformat(),
            "data": data or {},
        }

    def generate_xlsx_report(self, workbook, data, objs):
        owner_values = self._wms_owner_values(data)
        only_in_stock = bool(data and data.get("only_in_stock"))

        lines = self._get_lot_lines(owner_values["owner_ids"], only_in_stock)
        show_owner = self._wms_show_owner(lines.owner_id)

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0"})
        # Format intégré 14 : la date courte qu'Excel affiche selon la langue
        # du lecteur.
        date_fmt = workbook.add_format({"num_format": 14})

        sheet = workbook.add_worksheet("Inventaire fin de mois")
        # Les critères choisis, en tête : clients (ou tous), clôture, état du stock.
        row = 0
        sheet.write(
            row, 0,
            f"Inventaire fin de mois ({self._month_end_date().isoformat()}) — "
            f"{owner_values['owner_title']} : {owner_values['owner_label']}",
            bold,
        )
        row += 1
        sheet.write(
            row, 0,
            "Uniquement en stock : " + ("oui" if only_in_stock else "non"),
        )
        row += 1

        offset = self._wms_xlsx_header(
            sheet, bold, row,
            ["Article", "Lot", "DLC", "Palette", "Cartons", "Cartons restants", "Emplacement"],
            [40, 20, 15, 20, 15, 15, 30], show_owner,
        )
        row += 1

        if not lines:
            sheet.write(row, 0, "Aucun stock pour les critères choisis à la clôture du mois.")
            return

        for line in lines:
            if show_owner:
                self._wms_xlsx_owner_cell(sheet, row, line.owner_id.name)
            sheet.write(row, offset, line.product_id.display_name)
            sheet.write(row, offset + 1, line.lot_id.name or "")
            if line.expiry_date:
                sheet.write_datetime(row, offset + 2, line.expiry_date, date_fmt)
            sheet.write(row, offset + 3, line.pallet_id.name or "")
            sheet.write(row, offset + 4, line.carton_qty, number_fmt)
            sheet.write(row, offset + 5, line.residual_carton_qty, number_fmt)
            sheet.write(row, offset + 6, line.pallet_id.location_id.complete_name or "")
            row += 1
