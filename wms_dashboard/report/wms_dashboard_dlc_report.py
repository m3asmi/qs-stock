# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client report: "Situation DLC" — a read-only listing of ``wms.pallet.lot``
lines whose expiry date falls on or before the reference day plus a horizon in
calendar months, expired lots included, sorted by expiry (expired first, then
the nearest). The clients are optional and multiple (all when none).

DLC is read from ``wms.pallet.lot.expiry_date``, never from
``stock.lot.expiration_date`` — the project rule already applied by
``wms_reports`` and ``wms_package_label`` (a lot may sit on several
pallets with different expiry dates in 3PL; the pallet-scoped line is the
single source of truth). No amount is computed or recalculated here
(Regression 4). The daily alert (``wms_stock_snapshot._dlc_alert_lines``)
is another selection and is left as it is.
"""
import logging

from dateutil.relativedelta import relativedelta

from odoo import fields, models
from odoo.tools.misc import format_date

_logger = logging.getLogger(__name__)

DEFAULT_HORIZON_MONTHS = 3


class WmsDashboardDlcReport(models.AbstractModel):
    """QWeb/XLSX report model for the DLC situation."""

    _name = "report.wms_dashboard.report_wms_dashboard_dlc_situation"
    _inherit = ["report.report_xlsx.abstract", "wms.report.owner.filter"]
    _description = "DLC Situation Report"

    def _reference_date(self, value):
        """The day the horizon starts from: the one asked for, else the local
        day of the user (never the UTC day of the server)."""
        return fields.Date.to_date(value) or fields.Date.context_today(self)

    def _horizon_months(self, value):
        # 0 est un horizon valide (jusqu'au jour de référence) : seule une valeur
        # absente prend le défaut. `0 in (None, False)` serait vrai.
        if value is None or value == "":
            return DEFAULT_HORIZON_MONTHS
        return int(value)

    def _horizon_end(self, reference_date, horizon_months):
        """Last expiry day listed: the reference day plus calendar months."""
        return reference_date + relativedelta(months=horizon_months)

    def _get_lot_lines(
        self, owner_ids, only_in_stock, reference_date=None, horizon_months=None
    ):
        reference_date = self._reference_date(reference_date)
        limit = self._horizon_end(reference_date, self._horizon_months(horizon_months))
        # Aucun client choisi : tous les clients de la société courante.
        domain = [
            self._wms_owner_domain_term("owner_id", owner_ids),
            ("pallet_id.company_id", "=", self.env.company.id),
            ("expiry_date", "!=", False),
            # Les DLC déjà dépassées restent : elles sont les plus urgentes.
            ("expiry_date", "<=", limit),
        ]
        if only_in_stock:
            # Palette reçue et rangée : un brouillon n'est pas en stock.
            domain.append(("pallet_id.state", "=", "stored"))
        return self.env["wms.pallet.lot"].search(
            domain, order="expiry_date, owner_id, lot_id, id"
        )

    def _status_labels(self):
        return dict(self.env["wms.pallet"]._fields["state"]._description_selection(self.env))

    def _chamber_name(self, location):
        """The physical chamber holding the location, never the sanitary category.

        ``wms_chamber_id`` is added to ``stock.location`` by
        ``wms_warehouse_plan``, which this module does not depend on: the field is
        read only when it exists, and the column stays empty otherwise.
        """
        if "wms_chamber_id" not in self.env["stock.location"]._fields:
            return ""
        return location.wms_chamber_id.name or ""

    def _get_rows(self, lines, reference_date):
        statuses = self._status_labels()
        return [
            {
                "owner": line.owner_id.name or "",
                "reference": line.product_id.default_code or "",
                "product": line.product_id.name or "",
                "lot": line.lot_id.name or "",
                "pallet": line.pallet_id.name or "",
                "cartons": line.residual_carton_qty,
                "chamber": self._chamber_name(line.pallet_id.location_id),
                "location": line.pallet_id.location_id.complete_name or "",
                "production_date": line.pallet_id.production_date,
                "expiry_date": line.expiry_date,
                # Négatif quand la DLC est dépassée.
                "days_left": (line.expiry_date - reference_date).days,
                "status": statuses.get(line.pallet_id.state, ""),
            }
            for line in lines
        ]

    def _criteria(self, owner_values, reference_date, horizon_months):
        """The criteria printed at the head of the PDF and of the XLSX."""
        limit = self._horizon_end(reference_date, horizon_months)
        return {
            "horizon_months": horizon_months,
            "reference_label": format_date(self.env, reference_date),
            "limit_label": format_date(self.env, limit),
            "owner_title": owner_values["owner_title"],
            "owner_label": owner_values["owner_label"],
        }

    def _get_report_values(self, docids, data=None):
        owner_values = self._wms_owner_values(data)
        only_in_stock = bool(data and data.get("only_in_stock"))
        reference_date = self._reference_date(data and data.get("reference_date"))
        horizon_months = self._horizon_months(data and data.get("horizon_months"))
        lines = self._get_lot_lines(
            owner_values["owner_ids"], only_in_stock, reference_date, horizon_months
        )
        return {
            **owner_values,
            "docs": lines,
            "rows": self._get_rows(lines, reference_date),
            "criteria": self._criteria(owner_values, reference_date, horizon_months),
            "only_in_stock": only_in_stock,
            "data": data or {},
        }

    def generate_xlsx_report(self, workbook, data, objs):
        values = self._get_report_values([], data)
        criteria = values["criteria"]

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0"})
        days_fmt = workbook.add_format({"num_format": "#,##0;-#,##0"})
        # Format intégré 14 : la date courte qu'Excel affiche selon la langue
        # du lecteur.
        date_fmt = workbook.add_format({"num_format": 14})

        sheet = workbook.add_worksheet("Situation DLC")
        # Les critères choisis, en tête : clients (ou tous), horizon, jour de
        # référence. Du texte saisi par un utilisateur s'écrit en chaîne, jamais
        # en formule.
        sheet.write_string(
            0, 0,
            f"Situation DLC — {criteria['owner_title']} : {criteria['owner_label']}",
            bold,
        )
        sheet.write_string(
            1, 0,
            f"Horizon : {criteria['horizon_months']} mois "
            f"(DLC au plus tard le {criteria['limit_label']})",
        )
        sheet.write_string(2, 0, f"Date de référence : {criteria['reference_label']}")

        headers = [
            "Client", "Référence", "Désignation", "Lot", "Palette", "Cartons",
            "Chambre", "Emplacement", "Date de fabrication", "DLC",
            "Jours restants", "Statut",
        ]
        widths = [25, 15, 40, 20, 20, 12, 20, 30, 18, 15, 15, 15]
        for col, (header, width) in enumerate(zip(headers, widths)):
            sheet.set_column(col, col, width)
            sheet.write_string(4, col, header, bold)

        row = 5
        if not values["rows"]:
            sheet.write_string(row, 0, "Aucun lot avec DLC dans cet horizon.")
            return
        for item in values["rows"]:
            for col, key in enumerate(
                ("owner", "reference", "product", "lot", "pallet")
            ):
                sheet.write_string(row, col, item[key])
            sheet.write_number(row, 5, item["cartons"], number_fmt)
            sheet.write_string(row, 6, item["chamber"])
            sheet.write_string(row, 7, item["location"])
            if item["production_date"]:
                sheet.write_datetime(row, 8, item["production_date"], date_fmt)
            sheet.write_datetime(row, 9, item["expiry_date"], date_fmt)
            sheet.write_number(row, 10, item["days_left"], days_fmt)
            sheet.write_string(row, 11, item["status"])
            row += 1
