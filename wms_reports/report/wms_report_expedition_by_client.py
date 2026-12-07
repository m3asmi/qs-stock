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
    _inherit = ["report.report_xlsx.abstract", "wms.report.owner.filter"]
    _description = "Expedition by Client Report"

    def _wms_owner_domain(self, owner_ids):
        """Domaine de propriété d'une ligne de mouvement pour ces clients.

        ``owner_ids`` vide : tous les clients, c'est-à-dire toute ligne dont la
        palette (ou, sans palette, le bon) a un propriétaire.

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
        owner_ids = self._wms_owner_ids(owner_ids)
        picking_term = self._wms_owner_domain_term("picking_id.owner_id", owner_ids)
        if "wms.pallet" not in self.env:
            return [picking_term]
        pallets = self.env["wms.pallet"].search([("package_id", "!=", False)])
        owned_package_ids = pallets.filtered(
            lambda pallet: pallet.owner_id.id in owner_ids
            if owner_ids
            else pallet.owner_id
        ).package_id.ids
        all_package_ids = pallets.package_id.ids
        return [
            "|",
            ("package_id", "in", owned_package_ids),
            "&",
            ("package_id", "not in", all_package_ids),
            picking_term,
        ]

    def _wms_line_owner(self, line):
        """Le client d'une ligne : celui de sa palette, sinon celui du bon."""
        pallet = line.package_id.wms_pallet_id[:1] if "wms.pallet" in self.env else False
        return (pallet and pallet.owner_id) or line.picking_id.owner_id

    def _wms_report_tz(self, owner_ids):
        """Fuseau du rapport : celui du client, sinon de la société, sinon de
        l'utilisateur ; UTC en dernier recours.

        Odoo stocke ses horodatages en UTC naïf. Lus tels quels, une
        expédition de 00:30 au Maroc le 1er du mois tombe dans le mois
        précédent et s'affiche une heure plus tôt. Le client d'abord : le
        rapport est son document, rendu déjà dans sa langue.
        """
        owner_ids = self._wms_owner_ids(owner_ids)
        owner = self.env["res.partner"].browse(owner_ids).exists() if len(owner_ids) == 1 else None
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

    def _get_expedition_moves(self, owner_ids, date_from, date_to):
        """Return validated outgoing stock.move.line records for the owners and date range.

        Ownership is resolved through `wms.pallet` — see `_wms_owner_domain`.
        The period is in local days (see `_wms_report_tz`): from local
        midnight of ``date_from`` up to, excluded, local midnight after
        ``date_to``.
        """
        domain = [
            ("picking_id.picking_type_code", "=", "outgoing"),
            ("picking_id.state", "=", "done"),
            ("company_id", "=", self.env.company.id),
        ] + self._wms_owner_domain(owner_ids)
        tz_name = self._wms_report_tz(owner_ids)
        if date_from:
            start = self._wms_utc_bound(fields.Date.to_date(date_from), tz_name)
            domain.append(("date", ">=", start))
        if date_to:
            end_day = fields.Date.to_date(date_to) + timedelta(days=1)
            domain.append(("date", "<", self._wms_utc_bound(end_day, tz_name)))
        return self.env["stock.move.line"].search(domain, order="date asc")

    def _get_report_values(self, docids, data=None):
        owner_values = self._wms_owner_values(data)
        owner = owner_values["owner"]
        owner_ids = owner_values["owner_ids"]
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")
        move_lines = self._get_expedition_moves(owner_ids, date_from, date_to)
        line_owners = {line.id: self._wms_line_owner(line) for line in move_lines}
        owner_lang = owner.lang if len(owner) == 1 else False
        report_lang = _resolve_active_lang(self.env, owner_lang)
        report_dir = _lang_to_dir(report_lang)
        owner_values.update(self._wms_owner_texts(owner_ids, owner, report_lang))
        return {
            **owner_values,
            "docs": move_lines,
            "line_owners": line_owners,
            "show_owner": self._wms_show_owner(line_owners.values()),
            "date_from": fields.Date.to_date(date_from),
            "date_to": fields.Date.to_date(date_to),
            "report_tz": self._wms_report_tz(owner_ids),
            "data": data or {},
            "report_lang": report_lang,
            "report_dir": report_dir,
        }

    def generate_xlsx_report(self, workbook, data, objs):
        """Generate XLSX expedition report for the given owner and date range."""
        owner_values = self._wms_owner_values(data)
        owner_ids = owner_values["owner_ids"]
        date_from = data and data.get("date_from")
        date_to = data and data.get("date_to")

        move_lines = self._get_expedition_moves(owner_ids, date_from, date_to)
        tz_name = self._wms_report_tz(owner_ids)
        line_owners = {line.id: self._wms_line_owner(line) for line in move_lines}
        show_owner = self._wms_show_owner(line_owners.values())

        bold = workbook.add_format({"bold": True})
        number_fmt = workbook.add_format({"num_format": "#,##0.00"})
        # Formats intégrés 14 (date courte) et 22 (date et heure courtes) :
        # Excel les affiche selon la langue du lecteur.
        period_fmt = workbook.add_format({"bold": True, "num_format": 14})
        date_fmt = workbook.add_format({"num_format": 22})

        sheet = workbook.add_worksheet("Expéditions")
        # Les critères choisis, en tête : clients (ou tous), puis la période.
        row = 0
        title = owner_values["owner_title"]
        label = owner_values["owner_label"]
        sheet.write(row, 0, f"Expéditions — {title} : {label}", bold)
        sheet.write(row, 2, "Du", bold)
        if date_from:
            sheet.write_datetime(row, 3, fields.Date.to_date(date_from), period_fmt)
        sheet.write(row, 4, "au", bold)
        if date_to:
            sheet.write_datetime(row, 5, fields.Date.to_date(date_to), period_fmt)
        row += 1
        row += 1

        offset = self._wms_xlsx_header(
            sheet, bold, row,
            ["Date", "Référence BL", "Produit", "Qté Expédiée", "Unité", "Destination"],
            [25, 20, 40, 15, 15, 30], show_owner,
        )
        row += 1

        if not move_lines:
            sheet.write(row, 0, "Aucune expédition pour les critères choisis.")
            return

        for line in move_lines:
            if show_owner:
                self._wms_xlsx_owner_cell(sheet, row, line_owners[line.id].name)
            if line.date:
                sheet.write_datetime(row, offset, self._wms_local(line.date, tz_name), date_fmt)
            sheet.write(row, offset + 1, line.picking_id.name or "")
            sheet.write(row, offset + 2, line.product_id.display_name)
            # O19: qty_done renamed to quantity
            sheet.write(row, offset + 3, line.quantity, number_fmt)
            sheet.write(row, offset + 4, line.uom_id.name)
            sheet.write(row, offset + 5, line.location_dest_id.complete_name)
            row += 1
