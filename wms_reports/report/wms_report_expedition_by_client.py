# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import logging
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from odoo import api, fields, models

from .wms_report_delivery_note import _lang_to_dir, _resolve_active_lang

_logger = logging.getLogger(__name__)


class WmsReportExpeditionByClient(models.AbstractModel):
    """QWeb/XLSX report model for per-client outgoing expedition moves."""

    _name = "report.wms_reports.report_wms_expedition_by_client"
    _inherit = "report.report_xlsx.abstract"
    _description = "Expedition by Client Report"

    def _wms_owner_domain(self, owner_id):
        """Domaine de propriété d'une ligne de mouvement pour ce client.

        Ce n'est pas ``stock.move.line.owner_id``, et la raison mérite d'être
        exacte. Ce champ est la consignation native d'Odoo. Le coeur le
        renseigne bien, mais tard et sous condition : ``_action_done``
        recopie ``picking.owner_id`` sur les lignes **à la validation**, et
        seulement si l'en-tête du picking porte un propriétaire
        (``stock/models/stock_picking.py``). Un picking validé sans
        ``owner_id`` d'en-tête — tout ce qui ne vient pas de
        ``wms_outbound_request``, qui lui le pose — garde donc des lignes
        sans propriétaire, et disparaissait silencieusement du rapport.

        La ségrégation client est, elle, portée de bout en bout par
        ``wms.pallet.owner_id`` (voir
        ``wms_picking_strategy.stock_move._wms_reserve_pallets``) : elle
        existe dès la réservation, sans dépendre d'une recopie faite à la
        validation. C'est la source retenue ici, comme pour le bon de
        livraison (``_wms_goods_owner``).

        La palette prime, et le repli sur ``picking.owner_id`` ne joue que
        pour les lignes dont aucun colis n'est rattaché à une palette : une
        ligne dont la palette appartient au client B ne doit jamais remonter
        dans le rapport du client A, même si l'en-tête du picking porte A.
        """
        if "wms.pallet" not in self.env:
            return [("picking_id.owner_id", "=", owner_id)]
        pallets = self.env["wms.pallet"].search([("package_id", "!=", False)])
        owned_package_ids = pallets.filtered(
            lambda pallet: pallet.owner_id.id == owner_id
        ).package_id.ids
        all_package_ids = pallets.package_id.ids
        return [
            "|",
            ("package_id", "in", owned_package_ids),
            "&",
            ("package_id", "not in", all_package_ids),
            ("picking_id.owner_id", "=", owner_id),
        ]

    def _wms_report_tz(self, owner_id):
        """Fuseau du rapport : celui du client, sinon de la société, sinon de
        l'utilisateur ; UTC en dernier recours.

        Odoo stocke ses horodatages en UTC naïf. Lus tels quels, une
        expédition de 00:30 au Maroc le 1er du mois tombe dans le mois
        précédent et s'affiche une heure plus tôt. Le client d'abord : le
        rapport est son document, rendu déjà dans sa langue.
        """
        owner = self.env["res.partner"].browse(owner_id) if owner_id else None
        return (
            (owner and owner.tz)
            or self.env.company.partner_id.tz
            or self.env.user.tz
            or "UTC"
        )

    @api.model
    def _wms_utc_bound(self, day, tz_name):
        """Minuit local de ``day`` dans ``tz_name``, en UTC naïf comme Odoo le
        stocke."""
        local = datetime.combine(day, time.min, tzinfo=ZoneInfo(tz_name))
        return local.astimezone(UTC).replace(tzinfo=None)

    @api.model
    def _wms_local(self, timestamp, tz_name):
        """``timestamp`` (UTC naïf) à l'heure locale, sans fuseau : la forme
        qu'attend une cellule Excel."""
        return (
            timestamp.replace(tzinfo=UTC)
            .astimezone(ZoneInfo(tz_name))
            .replace(tzinfo=None)
        )

    def _get_expedition_moves(self, owner_id, date_from, date_to):
        """Return validated outgoing stock.move.line records for the owner and date range.

        Ownership is resolved through `wms.pallet` — see `_wms_owner_domain`.
        The period is in local days (see `_wms_report_tz`): from local
        midnight of ``date_from`` up to, excluded, local midnight after
        ``date_to``.
        """
        domain = [
            ("picking_id.picking_type_code", "=", "outgoing"),
            ("picking_id.state", "=", "done"),
        ] + self._wms_owner_domain(owner_id)
        tz_name = self._wms_report_tz(owner_id)
        if date_from:
            start = self._wms_utc_bound(fields.Date.to_date(date_from), tz_name)
            domain.append(("date", ">=", start))
        if date_to:
            end_day = fields.Date.to_date(date_to) + timedelta(days=1)
            domain.append(("date", "<", self._wms_utc_bound(end_day, tz_name)))
        return self.env["stock.move.line"].search(domain, order="date asc")

    def _get_report_values(self, docids, data=None):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "")
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")
        if owner_id:
            owner = self.env["res.partner"].browse(owner_id)
        else:
            owner = self.env["res.partner"]
        move_lines = self._get_expedition_moves(owner_id, date_from, date_to)
        owner_lang = owner.lang if owner else False
        report_lang = _resolve_active_lang(self.env, owner_lang)
        report_dir = _lang_to_dir(report_lang)
        return {
            "docs": move_lines,
            "owner": owner,
            "owner_name": owner_name,
            "date_from": fields.Date.to_date(date_from),
            "date_to": fields.Date.to_date(date_to),
            "report_tz": self._wms_report_tz(owner_id),
            "data": data or {},
            "report_lang": report_lang,
            "report_dir": report_dir,
        }

    def generate_xlsx_report(self, workbook, data, objs):
        """Generate XLSX expedition report for the given owner and date range."""
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "Client inconnu")
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")

        move_lines = self._get_expedition_moves(owner_id, date_from, date_to)
        tz_name = self._wms_report_tz(owner_id)

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0.00"})
        # Formats intégrés 14 (date courte) et 22 (date et heure courtes) :
        # Excel les affiche selon la langue du lecteur.
        period_fmt = workbook.add_format({"bold": True, "num_format": 14})
        date_fmt = workbook.add_format({"num_format": 22})

        sheet = workbook.add_worksheet("Expéditions")
        sheet.set_column(0, 0, 25)  # Date
        sheet.set_column(1, 1, 20)  # Picking ref
        sheet.set_column(2, 2, 40)  # Product
        sheet.set_column(3, 3, 15)  # Qty done
        sheet.set_column(4, 4, 15)  # UoM
        sheet.set_column(5, 5, 30)  # Dest location

        row = 0
        sheet.write(row, 0, f"Expéditions du client : {owner_name}", bold)
        sheet.write(row, 2, "Du", bold)
        if date_from:
            sheet.write_datetime(row, 3, fields.Date.to_date(date_from), period_fmt)
        sheet.write(row, 4, "au", bold)
        if date_to:
            sheet.write_datetime(row, 5, fields.Date.to_date(date_to), period_fmt)
        row += 1
        row += 1

        headers = ["Date", "Référence BL", "Produit", "Qté Expédiée", "Unité", "Destination"]
        for col, header in enumerate(headers):
            sheet.write(row, col, header, bold)
        row += 1

        if not move_lines:
            sheet.write(row, 0, "Aucune expédition pour ce client / cette période.")
            return

        for line in move_lines:
            if line.date:
                sheet.write_datetime(row, 0, self._wms_local(line.date, tz_name), date_fmt)
            sheet.write(row, 1, line.picking_id.name or "")
            sheet.write(row, 2, line.product_id.display_name)
            sheet.write(row, 3, line.quantity, number_fmt)  # O19: qty_done renamed to quantity
            sheet.write(row, 4, line.uom_id.name)
            sheet.write(row, 5, line.location_dest_id.complete_name)
            row += 1
