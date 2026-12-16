# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client report: "Situation stock" (temps réel/demande), "Palettes / cartons"
(temps réel) and "Stock par lot" (à la demande) — three rows of the client
report table, all satisfied by one owner-scoped, read-only listing of
``wms.pallet``, one line per pallet and lot: a pallet holding two lots shows
each lot with its own cartons and DLC, read from its ``wms.pallet.lot`` lines
as the month-end inventory does. No amount is computed or recalculated here
(Regression 4) : every figure read already exists on the pallet or its lot line.
"""
import logging

from odoo import models

_logger = logging.getLogger(__name__)


class WmsDashboardPalletReport(models.AbstractModel):
    """QWeb/XLSX report model for the owner-scoped pallet/lot situation."""

    _name = "report.wms_dashboard.report_wms_dashboard_pallet_situation"
    _inherit = ["report.report_xlsx.abstract", "wms.report.owner.filter"]
    _description = "Pallet / Lot Situation Report"

    def _get_pallets(self, owner_ids, only_in_stock):
        # Aucun client choisi : tous les clients de la société courante.
        domain = [
            self._wms_owner_domain_term("owner_id", owner_ids),
            ("company_id", "=", self.env.company.id),
        ]
        if only_in_stock:
            # En stock = reçue et rangée. Une palette annoncée, jamais reçue
            # (brouillon), n'entre dans aucune base (décision du 9 octobre 2026).
            domain.append(("state", "=", "stored"))
        return self.env["wms.pallet"].search(domain, order="lot_id, name")

    def _get_rows(self, owner_ids, only_in_stock):
        """Une ligne par palette et par lot.

        Le lot, ses cartons restants et sa DLC viennent de la ligne de lot :
        ``pallet.lot_id`` n'est que le lot à la DLC la plus proche, et une
        palette de deux lots y rangeait tous ses cartons. Une palette sans
        ligne de lot garde sa propre ligne.
        """
        rows = []
        for pallet in self._get_pallets(owner_ids, only_in_stock):
            for line in pallet.lot_line_ids.sorted(lambda line: line.id) or [None]:
                source = line or pallet
                rows.append(
                    {
                        "pallet": pallet,
                        "lot": source.lot_id,
                        "residual_carton_qty": source.residual_carton_qty,
                        "expiry_date": source.expiry_date,
                    }
                )
        return rows

    def _get_report_values(self, docids, data=None):
        owner_values = self._wms_owner_values(data)
        only_in_stock = bool(data and data.get("only_in_stock"))
        rows = self._get_rows(owner_values["owner_ids"], only_in_stock)
        return {
            **owner_values,
            "docs": rows,
            "show_owner": self._wms_show_owner(row["pallet"].owner_id for row in rows),
            "only_in_stock": only_in_stock,
            "data": data or {},
        }

    def generate_xlsx_report(self, workbook, data, objs):
        owner_values = self._wms_owner_values(data)
        only_in_stock = bool(data and data.get("only_in_stock"))

        rows = self._get_rows(owner_values["owner_ids"], only_in_stock)
        show_owner = self._wms_show_owner(row["pallet"].owner_id for row in rows)

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0"})
        # Format intégré 14 : la date courte qu'Excel affiche selon la langue
        # du lecteur.
        date_fmt = workbook.add_format({"num_format": 14})

        sheet = workbook.add_worksheet("Palettes par lot")
        # Les critères choisis, en tête : clients (ou tous), état du stock.
        row = 0
        sheet.write(
            row, 0,
            f"Palettes / Lots — {owner_values['owner_title']} : {owner_values['owner_label']}",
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
            ["Palette", "Lot", "Article", "Cartons restants", "Entamée", "DLC", "Emplacement"],
            [20, 20, 40, 15, 15, 15, 30], show_owner,
        )
        row += 1

        if not rows:
            sheet.write(row, 0, "Aucune palette pour les critères choisis.")
            return

        for line in rows:
            pallet = line["pallet"]
            if show_owner:
                self._wms_xlsx_owner_cell(sheet, row, pallet.owner_id.name)
            sheet.write(row, offset, pallet.name)
            sheet.write(row, offset + 1, line["lot"].name or "")
            sheet.write(row, offset + 2, pallet.product_id.display_name)
            # Les cartons de ce lot encore sur la palette : une palette entamée
            # ne porte plus ceux qu'elle a reçus.
            sheet.write(row, offset + 3, line["residual_carton_qty"], number_fmt)
            sheet.write(row, offset + 4, "Oui" if pallet.is_open else "Non")
            if line["expiry_date"]:
                sheet.write_datetime(row, offset + 5, line["expiry_date"], date_fmt)
            sheet.write(row, offset + 6, pallet.location_id.complete_name or "")
            row += 1
