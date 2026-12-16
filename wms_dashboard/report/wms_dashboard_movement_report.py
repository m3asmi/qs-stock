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
    _inherit = ["report.report_xlsx.abstract", "wms.report.owner.filter"]
    _description = "Movement Report (Entrées / Sorties)"

    def _get_move_lines(
        self, owner_ids, date_from, date_to, direction, product_id=False, lot_id=False
    ):
        # Aucun client choisi : tous les clients de la société courante.
        domain = [
            ("state", "=", "done"),
            ("company_id", "=", self.env.company.id),
            "|",
            self._wms_owner_domain_term("package_id.wms_pallet_id.owner_id", owner_ids),
            self._wms_owner_domain_term("result_package_id.wms_pallet_id.owner_id", owner_ids),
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

    def _wms_line_owner(self, line, owner_ids):
        """Le client d'une ligne : le propriétaire de la palette, de l'un ou
        l'autre côté du mouvement, parmi les clients demandés."""
        owner_ids = self._wms_owner_ids(owner_ids)
        for package in (line.package_id, line.result_package_id):
            owner = package.wms_pallet_id[:1].owner_id
            if owner and (not owner_ids or owner.id in owner_ids):
                return owner
        return self.env["res.partner"]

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
        owner_values = self._wms_owner_values(data)
        owner_ids = owner_values["owner_ids"]
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")
        direction = (data and data.get("direction")) or "both"
        product_id = (data and data.get("product_id")) or False
        lot_id = (data and data.get("lot_id")) or False
        move_lines = self._get_move_lines(
            owner_ids, date_from, date_to, direction, product_id=product_id, lot_id=lot_id
        )
        pallets_in, pallets_out = self._pallet_totals(move_lines)
        line_owners = {line.id: self._wms_line_owner(line, owner_ids) for line in move_lines}
        return {
            **owner_values,
            "docs": move_lines,
            "line_owners": line_owners,
            "show_owner": self._wms_show_owner(line_owners.values()),
            "criteria": self._criteria_text(direction, product_id, lot_id),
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

    def _criteria_text(self, direction, product_id, lot_id):
        """Les critères autres que le client et la période, tels que choisis."""
        criteria = [
            "Sens : "
            + {"in": "Entrées", "out": "Sorties"}.get(direction, "Entrées et sorties")
        ]
        if product_id:
            product = self.env["product.product"].browse(product_id)
            criteria.append(f"Article : {product.display_name}")
        if lot_id:
            criteria.append(f"Lot : {self.env['stock.lot'].browse(lot_id).name}")
        return " | ".join(criteria)

    def generate_xlsx_report(self, workbook, data, objs):
        owner_values = self._wms_owner_values(data)
        owner_ids = owner_values["owner_ids"]
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")
        direction = (data and data.get("direction")) or "both"
        product_id = (data and data.get("product_id")) or False
        lot_id = (data and data.get("lot_id")) or False

        move_lines = self._get_move_lines(
            owner_ids, date_from, date_to, direction, product_id=product_id, lot_id=lot_id
        )
        line_owners = {line.id: self._wms_line_owner(line, owner_ids) for line in move_lines}
        show_owner = self._wms_show_owner(line_owners.values())

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0.00"})

        sheet = workbook.add_worksheet("Mouvements")
        # Les critères choisis, en tête : clients (ou tous), période, puis le
        # reste (sens, article, lot).
        row = 0
        sheet.write(
            row, 0,
            f"Mouvements — {owner_values['owner_title']} : {owner_values['owner_label']}",
            bold,
        )
        sheet.write(
            row,
            3,
            f"Du: {_period_date(self.env, date_from)} Au: {_period_date(self.env, date_to)}",
            bold,
        )
        row += 1
        sheet.write(row, 0, self._criteria_text(direction, product_id, lot_id))
        row += 1

        offset = self._wms_xlsx_header(
            sheet, bold, row,
            ["Date", "Sens", "Référence", "Produit", "Quantité", "Destination"],
            [20, 20, 20, 40, 15, 30], show_owner,
        )
        row += 1

        if not move_lines:
            sheet.write(row, 0, "Aucun mouvement pour les critères choisis.")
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
            if show_owner:
                self._wms_xlsx_owner_cell(sheet, row, line_owners[line.id].name)
            sheet.write(row, offset, date_val)
            sheet.write(row, offset + 1, sens)
            sheet.write(row, offset + 2, line.picking_id.name or "")
            sheet.write(row, offset + 3, line.product_id.display_name)
            sheet.write(row, offset + 4, line.quantity, number_fmt)
            sheet.write(row, offset + 5, line.location_dest_id.complete_name or "")
            row += 1
