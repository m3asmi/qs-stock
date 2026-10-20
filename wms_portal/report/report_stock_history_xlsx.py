# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import logging

from odoo import models
from odoo.tools import get_lang

_logger = logging.getLogger(__name__)


class ReportWmsPortalStockHistoryXlsx(models.AbstractModel):
    _name = "report.wms_portal.stock_history_xlsx"
    _description = "Portal — Stock History XLSX Report"
    _inherit = "report.report_xlsx.abstract"

    def generate_xlsx_report(self, workbook, data, objs):
        """Write one sheet per export record (one per HTTP request).

        Columns: Product | Location | Lot / Serial | [Owner] | Qty |
        Stock at Date
        Les lignes sont résolues par l'export depuis son périmètre et sa date —
        à une date passée, aucun quant ne représente l'état d'alors.
        Re-filters on owner before writing rows as defence-in-depth.

        Les libellés suivent la langue du contexte, celle du client que le
        contrôleur y pose ; une langue qui s'écrit de droite à gauche, l'arabe,
        retourne la feuille.

        La colonne Propriétaire n'a d'intérêt que si les lignes retenues
        couvrent plusieurs propriétaires (sociétés filles) : le cas usuel
        d'un client ne voyant que son propre stock n'a rien à y lire — même
        règle que sur l'écran et le PDF.
        """
        bold = workbook.add_format({"bold": True})
        # Format intégré 14 : la date courte du tableur, affichée dans la
        # langue de celui qui ouvre le fichier, et une vraie date, triable.
        date_fmt = workbook.add_format({"num_format": 14})
        right_to_left = get_lang(self.env).direction == "rtl"

        for export_rec in objs:
            allowed_owner_ids = export_rec.owner_partner_ids.ids
            sheet = workbook.add_worksheet(self.env._("Stock History"))
            if right_to_left:
                sheet.right_to_left()

            # Defence-in-depth: re-filter before writing, and only then
            # decide whether the Owner column has anything to say.
            rows = []
            for line in export_rec._wms_lines():
                if line.owner_id.id not in allowed_owner_ids:
                    _logger.warning(
                        "wms_portal XLSX: ligne du propriétaire %s hors périmètre — ignorée",
                        line.owner_id.id,
                    )
                    continue
                rows.append(line)
            show_owner_column = len({line.owner_id.id for line in rows}) > 1

            headers = [
                self.env._("Product"),
                self.env._("Location"),
                self.env._("Lot / Serial"),
            ]
            if show_owner_column:
                headers.append(self.env._("Owner"))
            headers += [self.env._("Qty"), self.env._("Stock at Date")]
            for col, header in enumerate(headers):
                sheet.write(0, col, header, bold)

            sheet.set_column(0, 0, 40)  # Product
            sheet.set_column(1, 1, 35)  # Location
            sheet.set_column(2, 2, 20)  # Lot
            col = 3
            if show_owner_column:
                sheet.set_column(col, col, 30)  # Owner
                col += 1
            sheet.set_column(col, col, 12)  # Qty
            sheet.set_column(col + 1, col + 1, 14)  # Date

            row = 1
            for line in rows:
                lot_name = line.lot_id.name if line.lot_id else ""
                # Le client ne voit que la chambre, jamais le chemin interne
                # complet de l'emplacement (allée/rack/niveau/palette).
                chamber_name = (
                    line.location_id.wms_chamber_id.name
                    if line.location_id.wms_chamber_id
                    else ""
                )
                col = 0
                sheet.write(row, col, line.product_id.display_name)
                col += 1
                sheet.write(row, col, chamber_name)
                col += 1
                sheet.write(row, col, lot_name)
                col += 1
                if show_owner_column:
                    sheet.write(row, col, line.owner_id.display_name)
                    col += 1
                sheet.write(row, col, line.quantity)
                col += 1
                sheet.write_datetime(row, col, export_rec.history_date, date_fmt)
                row += 1
