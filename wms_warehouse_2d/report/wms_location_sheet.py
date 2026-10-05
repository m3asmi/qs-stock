# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import models


class WmsLocationSheetReport(models.AbstractModel):
    """Fiche de localisation imprimable.

    Le plan 2D montre *où* se trouve la marchandise ; la fiche en donne la
    preuve écrite, celle qu'on glisse dans un dossier ou qu'on envoie à un
    client : emplacement exact, article, lot, DLC, propriétaire, quantité et
    date d'entrée.

    Les lignes viennent du service du plan plutôt que d'une seconde lecture
    des quants : deux lectures finiraient par diverger, et c'est précisément
    la fiche imprimée qui ferait foi le jour où elles divergent.
    """

    _name = "report.wms_warehouse_2d.report_wms_location_sheet"
    _description = "Location Sheet Report"

    def _get_report_values(self, docids, data=None):
        locations = self.env["stock.location"].browse(docids)
        service = self.env["wms.warehouse.map"]
        return {
            "doc_ids": docids,
            "doc_model": "stock.location",
            "docs": locations,
            "lines_by_location": {
                location.id: service.get_location_sheet_data(location.id)
                for location in locations
            },
        }
