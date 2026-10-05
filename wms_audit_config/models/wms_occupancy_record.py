# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import api, models


class WmsOccupancyRecord(models.Model):
    """Câble la couverture contractuelle sur le jour métier (INV-135, TASK-085).

    ``wms_forfait_overrun`` seul retombe sur le jour calendaire UTC naïf ;
    avec ce module installé, ``_contract_covers_datetime`` compare le relevé
    au jour métier de la société (fuseau de clôture) plutôt qu'à un
    ``.date()`` implicite. Aucune règle de couverture ne change de sens :
    seule la journée à laquelle un relevé est rattaché peut différer d'un
    jour autour de minuit local.
    """

    _inherit = "wms.occupancy.record"

    @api.model
    def _wms_business_day_of(self, timestamp):
        return self.env.company.wms_business_day(timestamp)
