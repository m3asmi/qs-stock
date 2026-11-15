# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Client report: "Entrées du mois", "Sorties du mois" and "Mouvements" — one
owner-scoped, read-only listing of validated ``stock.move.line`` records.

Ownership resolution (domain fact, verified) : the owner of a move line is
never ``stock.move.line.owner_id`` (Odoo's native consignment, never
populated in this repo) — it is reached through the pallet the line's
package carries, ``wms.pallet.owner_id``, via either side of the move
(``package_id`` — the pallet before the move — or ``result_package_id`` —
after). A sibling module (``wms_reports``' expedition-by-client report)
still filters on the native ``move_line.owner_id`` and is therefore silently
empty in this repo; that module is out of this task's write ownership, so
it is reported rather than fixed here.
"""
import logging
from datetime import timedelta

from odoo import fields, models
from odoo.tools.misc import format_date

_logger = logging.getLogger(__name__)

_DIRECTION_CODE = {"in": "incoming", "out": "outgoing"}


def _period_date(env, value):
    # The period reads in the date format of the user's language
    return format_date(env, value) if value else ""


class WmsDashboardMovementReport(models.AbstractModel):
    """QWeb/XLSX report model for the owner-scoped movement listing."""

    _name = "report.wms_dashboard.report_wms_dashboard_movement"
    _inherit = "report.report_xlsx.abstract"
    _description = "Movement Report (Entrées / Sorties)"

    def _get_move_lines(
        self, owner_id, date_from, date_to, direction, product_id=False, lot_id=False
    ):
        domain = [
            ("state", "=", "done"),
            "|",
            ("package_id.wms_pallet_id.owner_id", "=", owner_id),
            ("result_package_id.wms_pallet_id.owner_id", "=", owner_id),
        ]
        # Jours locaux : le fuseau et la borne de fin de jour du relevé de
        # stock (``wms_stock_snapshot``, déjà chargé par ``wms_reports``).
        # Un jour UTC rangeait dans août une sortie de 0 h 30 le 1er septembre
        # à Casablanca, et en sortait celle de 0 h 30 le 1er août.
        snapshot = self.env["wms.stock.snapshot"]
        if date_from:
            day_before = fields.Date.to_date(date_from) - timedelta(days=1)
            domain.append(("date", ">", snapshot._wms_snapshot_cutoff(day_before)))
        if date_to:
            domain.append(
                ("date", "<=", snapshot._wms_snapshot_cutoff(fields.Date.to_date(date_to)))
            )
        code = _DIRECTION_CODE.get(direction)
        if code:
            domain.append(("picking_id.picking_type_code", "=", code))
        if product_id:
            domain.append(("product_id", "=", product_id))
        if lot_id:
            domain.append(("lot_id", "=", lot_id))
        return self.env["stock.move.line"].search(domain, order="date asc")

    @staticmethod
    def _pallet_totals(move_lines):
        """Distinct physical pallets touched by the selected transfer lines."""
        incoming = set()
        outgoing = set()
        for line in move_lines:
            if line.uom_id.is_zero(line.quantity):
                continue
            code = line.picking_id.picking_type_code
            if code == "incoming" and line.result_package_id.wms_pallet_id:
                incoming.add(line.result_package_id.id)
            elif code == "outgoing" and line.package_id.wms_pallet_id:
                outgoing.add(line.package_id.id)
        return len(incoming), len(outgoing)

    def _get_report_values(self, docids, data=None):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "")
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")
        direction = (data and data.get("direction")) or "both"
        owner = self.env["res.partner"].browse(owner_id) if owner_id else self.env["res.partner"]
        move_lines = self._get_move_lines(
            owner_id,
            date_from,
            date_to,
            direction,
            product_id=(data and data.get("product_id")) or False,
            lot_id=(data and data.get("lot_id")) or False,
        )
        pallets_in, pallets_out = self._pallet_totals(move_lines)
        return {
            "docs": move_lines,
            "owner": owner,
            "owner_name": owner_name,
            "date_from": date_from,
            "date_to": date_to,
            "period_from": _period_date(self.env, date_from),
            "period_to": _period_date(self.env, date_to),
            "direction": direction,
            "pallets_in": pallets_in,
            "pallets_out": pallets_out,
            # Les heures s'affichent dans le fuseau qui borne les jours.
            "day_tz": self.env["wms.stock.snapshot"]._wms_snapshot_tz(),
            "data": data or {},
        }

    def generate_xlsx_report(self, workbook, data, objs):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "Unknown")
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")
        direction = (data and data.get("direction")) or "both"

        move_lines = self._get_move_lines(
            owner_id,
            date_from,
            date_to,
            direction,
            product_id=(data and data.get("product_id")) or False,
            lot_id=(data and data.get("lot_id")) or False,
        )

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0.00"})

        sheet = workbook.add_worksheet("Mouvements")
        sheet.set_column(0, 0, 20)  # Date
        sheet.set_column(1, 1, 20)  # Sens
        sheet.set_column(2, 2, 20)  # Picking ref
        sheet.set_column(3, 3, 40)  # Product
        sheet.set_column(4, 4, 15)  # Qty
        sheet.set_column(5, 5, 30)  # Location dest

        row = 0
        sheet.write(row, 0, f"Mouvements — Client: {owner_name}", bold)
        sheet.write(
            row,
            3,
            f"Du: {_period_date(self.env, date_from)} Au: {_period_date(self.env, date_to)}",
            bold,
        )
        row += 2

        headers = ["Date", "Sens", "Référence", "Produit", "Quantité", "Destination"]
        for col, header in enumerate(headers):
            sheet.write(row, col, header, bold)
        row += 1

        if not move_lines:
            sheet.write(row, 0, "Aucun mouvement pour ce client / cette période.")
            return

        # Les heures s'affichent dans le fuseau qui borne les jours.
        local = self.with_context(tz=self.env["wms.stock.snapshot"]._wms_snapshot_tz())
        for line in move_lines:
            date_val = (
                fields.Datetime.context_timestamp(local, line.date).strftime("%Y-%m-%d %H:%M")
                if line.date
                else ""
            )
            code = line.picking_id.picking_type_code
            sens = {"incoming": "Entrée", "outgoing": "Sortie"}.get(code, code or "")
            sheet.write(row, 0, date_val)
            sheet.write(row, 1, sens)
            sheet.write(row, 2, line.picking_id.name or "")
            sheet.write(row, 3, line.product_id.display_name)
            sheet.write(row, 4, line.quantity, number_fmt)
            sheet.write(row, 5, line.location_dest_id.complete_name or "")
            row += 1
