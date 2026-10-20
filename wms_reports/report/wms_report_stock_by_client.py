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
    "_StockLine", ["product_id", "location_id", "quantity", "uom_id"]
)


class WmsReportStockByClient(models.AbstractModel):
    """QWeb/XLSX report model for per-client stock quantities."""

    _name = "report.wms_reports.report_wms_stock_by_client"
    _inherit = "report.report_xlsx.abstract"
    _description = "Stock by Client Report"

    def _get_stock_lines(self, owner_id, date):
        """Retourne les lignes de stock du client à la date demandée.

        Chemin rapide : à la date du jour (ou sans date), `stock.quant` reflète
        déjà l'état présent et est lu tel quel.

        Pour toute autre date, `stock.quant` ne doit PAS être interrogé : sur
        le socle Odoo 19, ce modèle ignore le contexte ``to_date`` (seul
        `product.product` l'honore, cf. `addons/stock/models/product.py`), si
        bien qu'une date passée rendait silencieusement le stock du jour. La
        seule source honnête d'un stock historique est
        `wms.stock.snapshot._compute_qty_at_date`, qui reconstitue la
        quantité à partir des `stock.move.line` à l'état 'done' jusqu'à la
        date demandée. Le résultat est un dict, pas des `stock.quant` : il est
        adapté en `_StockLine` pour que le template QWeb et le XLSX n'aient
        pas à connaître la différence.
        """
        today = fields.Date.context_today(self)
        target_date = fields.Date.from_string(date) if date else today
        if target_date >= today:
            # La société en est explicite : l'envoi mensuel tourne en service,
            # sans règle d'enregistrement, et ne doit livrer au client que le
            # stock de la société qui lui écrit.
            domain = [
                ("owner_id", "=", owner_id),
                ("location_id.usage", "=", "internal"),
                ("company_id", "in", self.env.companies.ids),
            ]
            return self.env["stock.quant"].search(domain)

        qty_map = self.env["wms.stock.snapshot"]._compute_qty_at_date(
            target_date, owner_id=owner_id
        )
        # `_compute_qty_at_date` n'applique aucun filtre quand `owner_id` est
        # vide : elle rend alors TOUS les propriétaires. La branche
        # `stock.quant`, elle, ne rend que le stock sans propriétaire. Sans
        # cette égalisation, une édition demandée à une date passée sans
        # client agrégerait le stock de tout l'entrepôt sous le nom d'un
        # seul — dans un entrepôt multi-client, ce n'est pas un écart
        # d'affichage.
        return self._stock_lines_from_qty_map(qty_map, owner_id or False)

    def _stock_lines_from_qty_map(self, qty_map, owner_id):
        """Convertit le dict de `_compute_qty_at_date` en `_StockLine` triées.

        `qty_map` est indexé par ``(owner_id, location_id, product_id,
        lot_id)`` (cf. docstring de `_compute_qty_at_date`) ; le lot n'est pas
        affiché par ce rapport, seule la quantité par (emplacement, produit)
        importe ici, agrégée tous lots confondus.
        """
        Product = self.env["product.product"]
        Location = self.env["stock.location"]
        aggregated = collections.defaultdict(float)
        for (row_owner_id, location_id, product_id, _lot_id), qty in qty_map.items():
            if row_owner_id != owner_id:
                continue
            aggregated[(location_id, product_id)] += qty

        lines = []
        for (location_id, product_id), qty in aggregated.items():
            product = Product.browse(product_id)
            location = Location.browse(location_id)
            lines.append(_StockLine(product, location, qty, product.uom_id))

        lines.sort(key=lambda line: (line.location_id.complete_name, line.product_id.display_name))
        return lines

    def _get_report_values(self, docids, data=None):
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "")
        date_str = data and data.get("date")
        date = fields.Date.from_string(date_str) if date_str else fields.Date.context_today(self)
        if owner_id:
            owner = self.env["res.partner"].browse(owner_id)
        else:
            owner = self.env["res.partner"]
        quants = self._get_stock_lines(owner_id, date_str)
        owner_lang = owner.lang if owner else False
        report_lang = _resolve_active_lang(self.env, owner_lang)
        report_dir = _lang_to_dir(report_lang)
        return {
            "docs": quants,
            "owner": owner,
            "owner_name": owner_name,
            "date": date,
            "data": data or {},
            "report_lang": report_lang,
            "report_dir": report_dir,
        }

    def generate_xlsx_report(self, workbook, data, objs):
        """Generate XLSX stock report for the given owner/date."""
        owner_id = data and data.get("owner_id")
        owner_name = data and data.get("owner_name", "Client inconnu")
        date_str = data and data.get("date")

        date = (
            fields.Date.from_string(date_str)
            if date_str
            else fields.Date.context_today(self)
        )

        quants = self._get_stock_lines(owner_id, date_str)

        bold = workbook.add_format({"bold": True})
        # Format intégré 14 : la date courte qu'Excel affiche selon la langue
        # du lecteur.
        date_fmt = workbook.add_format({"bold": True, "num_format": 14})
        number_fmt = workbook.add_format({"num_format": "#,##0.00"})

        sheet = workbook.add_worksheet("Stock par client")
        sheet.set_column(0, 0, 40)  # Product
        sheet.set_column(1, 1, 30)  # Location
        sheet.set_column(2, 2, 15)  # Qty
        sheet.set_column(3, 3, 15)  # UoM

        row = 0
        sheet.write(row, 0, f"Client : {owner_name}", bold)
        sheet.write(row, 2, "Date :", bold)
        sheet.write_datetime(row, 3, date, date_fmt)
        row += 1
        row += 1

        headers = ["Produit", "Emplacement", "Quantité", "Unité"]
        for col, header in enumerate(headers):
            sheet.write(row, col, header, bold)
        row += 1

        if not quants:
            sheet.write(row, 0, "Aucune donnée pour ce client / cette date.")
            return

        for quant in quants:
            sheet.write(row, 0, quant.product_id.display_name)
            sheet.write(row, 1, quant.location_id.complete_name)
            sheet.write(row, 2, quant.quantity, number_fmt)
            sheet.write(row, 3, quant.uom_id.name)
            row += 1
