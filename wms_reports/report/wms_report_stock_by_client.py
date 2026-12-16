# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
import collections
import logging

from odoo import fields, models

from .wms_report_delivery_note import _lang_to_dir, _resolve_active_lang

_logger = logging.getLogger(__name__)

# Ligne de stock exposant la même interface qu'un stock.quant (les champs lus
# par le template QWeb et par generate_xlsx_report ci-dessous), pour une date
# passée où aucun quant réel ne peut représenter l'état historique.
_StockLine = collections.namedtuple(
    "_StockLine", ["product_id", "location_id", "quantity", "uom_id", "owner_id"]
)


class WmsReportStockByClient(models.AbstractModel):
    """QWeb/XLSX report model for per-client stock quantities."""

    _name = "report.wms_reports.report_wms_stock_by_client"
    _inherit = ["report.report_xlsx.abstract", "wms.report.owner.filter"]
    _description = "Stock by Client Report"

    def _get_stock_lines(self, owner_ids, date):
        """Retourne les lignes de stock des clients à la date demandée.

        ``owner_ids`` vide : tous les clients (jamais le stock sans
        propriétaire) ; sinon ces clients seulement.

        Chemin rapide : à la date du jour (ou sans date), `stock.quant` reflète
        déjà l'état présent et est lu tel quel.

        Pour toute autre date, `stock.quant` ne doit PAS être interrogé : sur
        le socle Odoo 19, ce modèle ignore le contexte ``to_date`` (seul
        `product.product` l'honore, cf. `addons/stock/models/product.py`), si
        bien qu'une date passée rendait silencieusement le stock du jour. La
        seule source honnête d'un stock historique est
        `wms.stock.snapshot._compute_qty_at_date`, qui reconstitue les
        quantités à partir des `stock.move.line` à l'état 'done' jusqu'à la
        date demandée, pour un client ou pour tous. Le résultat est un dict,
        pas des `stock.quant` : il est adapté en `_StockLine` pour que le
        template QWeb et le XLSX n'aient pas à connaître la différence.
        """
        owner_ids = self._wms_owner_ids(owner_ids)
        today = fields.Date.context_today(self)
        target_date = fields.Date.from_string(date) if date else today
        if target_date >= today:
            # La société en est explicite : l'envoi mensuel tourne en service,
            # sans règle d'enregistrement, et ne doit livrer au client que le
            # stock de la société qui lui écrit.
            domain = [
                self._wms_owner_domain_term("owner_id", owner_ids),
                ("location_id.usage", "=", "internal"),
                ("company_id", "=", self.env.company.id),
            ]
            return self.env["stock.quant"].search(domain)

        # Le propriétaire est celui, natif, des lignes de mouvement (comme
        # stock.quant.owner_id), posé par les flux 3PL (picking pour
        # wms_reception_listing.py:673, ligne de mouvement pour
        # wms_initial_stock_import.py:596) : la même source que les
        # instantanés quotidiens. Un seul client se filtre à la lecture, sinon
        # tout est lu et filtré ici ; jamais le stock sans propriétaire.
        qty_map = self.env["wms.stock.snapshot"]._compute_qty_at_date(
            target_date, owner_id=owner_ids[0] if len(owner_ids) == 1 else None
        )
        return self._stock_lines_from_qty_map(qty_map, owner_ids)

    def _stock_lines_from_qty_map(self, qty_map, owner_ids):
        """Convertit le dict de `_compute_qty_at_date` en `_StockLine` triées.

        `qty_map` est indexé par ``(owner_id, location_id, product_id,
        lot_id)`` (cf. docstring de `_compute_qty_at_date`) ; le lot n'est pas
        affiché par ce rapport, seule la quantité par (client, emplacement,
        produit) importe ici, agrégée tous lots confondus.
        """
        Product = self.env["product.product"]
        Location = self.env["stock.location"]
        Owner = self.env["res.partner"]
        owner_ids = self._wms_owner_ids(owner_ids)
        aggregated = collections.defaultdict(float)
        for (row_owner_id, location_id, product_id, _lot_id), qty in qty_map.items():
            if owner_ids:
                if row_owner_id not in owner_ids:
                    continue
            elif not row_owner_id:
                continue
            aggregated[(row_owner_id, location_id, product_id)] += qty

        lines = []
        for (row_owner_id, location_id, product_id), qty in aggregated.items():
            product = Product.browse(product_id)
            location = Location.browse(location_id)
            lines.append(
                _StockLine(product, location, qty, product.uom_id, Owner.browse(row_owner_id))
            )

        lines.sort(
            key=lambda line: (
                line.owner_id.name or "",
                line.location_id.complete_name,
                line.product_id.display_name,
            )
        )
        return lines

    def _get_report_values(self, docids, data=None):
        owner_values = self._wms_owner_values(data)
        owner = owner_values["owner"]
        date_str = data and data.get("date")
        date = fields.Date.from_string(date_str) if date_str else fields.Date.context_today(self)
        quants = self._get_stock_lines(owner_values["owner_ids"], date_str)
        # La langue du client seulement quand le rapport n'en concerne qu'un.
        owner_lang = owner.lang if len(owner) == 1 else False
        report_lang = _resolve_active_lang(self.env, owner_lang)
        report_dir = _lang_to_dir(report_lang)
        owner_values.update(
            self._wms_owner_texts(owner_values["owner_ids"], owner, report_lang)
        )
        return {
            **owner_values,
            "docs": quants,
            "show_owner": self._wms_show_owner(line.owner_id for line in quants),
            "date": date,
            "data": data or {},
            "report_lang": report_lang,
            "report_dir": report_dir,
        }

    def generate_xlsx_report(self, workbook, data, objs):
        """Generate XLSX stock report for the given owner/date."""
        owner_values = self._wms_owner_values(data)
        date_str = data and data.get("date")

        date = (
            fields.Date.from_string(date_str)
            if date_str
            else fields.Date.context_today(self)
        )

        quants = self._get_stock_lines(owner_values["owner_ids"], date_str)
        show_owner = self._wms_show_owner(quant.owner_id for quant in quants)

        bold = workbook.add_format({"bold": True})
        # Format intégré 14 : la date courte qu'Excel affiche selon la langue
        # du lecteur.
        date_fmt = workbook.add_format({"bold": True, "num_format": 14})
        number_fmt = workbook.add_format({"num_format": "#,##0.00"})

        sheet = workbook.add_worksheet("Stock par client")
        # Les critères choisis, en tête : clients (ou tous), puis la date.
        row = 0
        sheet.write(
            row, 0, f"{owner_values['owner_title']} : {owner_values['owner_label']}", bold
        )
        sheet.write(row, 2, "Date :", bold)
        sheet.write_datetime(row, 3, date, date_fmt)
        row += 2

        offset = self._wms_xlsx_header(
            sheet, bold, row, ["Produit", "Emplacement", "Quantité", "Unité"],
            [40, 30, 15, 15], show_owner,
        )
        row += 1

        if not quants:
            sheet.write(row, 0, "Aucune donnée de stock pour les critères choisis.")
            return

        for quant in quants:
            if show_owner:
                self._wms_xlsx_owner_cell(sheet, row, quant.owner_id.name)
            sheet.write(row, offset, quant.product_id.display_name)
            sheet.write(row, offset + 1, quant.location_id.complete_name)
            sheet.write(row, offset + 2, quant.quantity, number_fmt)
            sheet.write(row, offset + 3, quant.uom_id.name)
            row += 1
