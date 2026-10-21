# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import api, models


class WmsOccupancyRecord(models.Model):
    """Câble la couverture contractuelle sur le jour métier (INV-135, TASK-085).

    ``wms_forfait_overrun`` seul rattache le relevé au jour du fuseau
    ``wms.stock.snapshot._wms_snapshot_tz``, celui des bornes du mois
    facturé ; avec ce module installé, ``_contract_covers_datetime`` le
    compare au jour métier de la société (fuseau de clôture), le fuseau que
    ``_wms_snapshot_tz`` prend aussi ici : les deux restent d'accord. Aucune
    règle de couverture ne change de sens.
    """

    _inherit = "wms.occupancy.record"

    @api.model
    def _wms_business_day_of(self, timestamp):
        return self.env.company.wms_business_day(timestamp)
