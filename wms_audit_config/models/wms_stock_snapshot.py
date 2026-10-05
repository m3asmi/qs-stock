# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import datetime

import pytz

from odoo import api, models


class WmsStockSnapshot(models.Model):
    """Câble la clôture du snapshot sur le jour métier (INV-135, TASK-085).

    ``wms_stock_snapshot`` seul clôture chaque jour à 23:59:59 UTC naïf (voir
    sa docstring — point d'extension déclaré nommément pour ce module). Avec
    ``wms_audit_config`` installé, le dernier instant inclus dans le snapshot
    du jour devient la fin du jour métier dans le fuseau de clôture de la
    société, ramenée en UTC naïf comme Odoo stocke ses horodatages.
    """

    _inherit = "wms.stock.snapshot"

    @api.model
    def _wms_snapshot_cutoff(self, snapshot_date):
        company = self.env.company
        closing_tz = pytz.timezone(company._wms_resolve_closing_tz())
        start_of_next_day = closing_tz.localize(
            datetime.datetime.combine(
                snapshot_date + datetime.timedelta(days=1), datetime.time.min
            )
        )
        last_second = start_of_next_day - datetime.timedelta(seconds=1)
        return last_second.astimezone(pytz.utc).replace(tzinfo=None)
