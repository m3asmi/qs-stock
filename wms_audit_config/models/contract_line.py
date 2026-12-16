# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import models


class ContractLine(models.Model):
    """Câble la Règle fin de mois sur le jour métier (INV-135, TASK-085).

    ``wms_3pl_billing`` seul prend le jour dans le fuseau du relevé de fin de
    mois ; avec ce module installé, la coupure de jour utilisée par
    ``_compute_late_entry_qty`` passe par ``res.company.wms_business_day``
    (fuseau de clôture), que ce module donne aussi au relevé
    (``wms.stock.snapshot._wms_snapshot_tz``) : le jour d'une réception et
    les bornes du mois facturé restent dans le même fuseau. Aucune formule
    de montant ne change.
    """

    _inherit = "contract.line"

    def _wms_business_day_of(self, timestamp):
        self.ensure_one()
        company = self.contract_id.company_id or self.env.company
        return company.wms_business_day(timestamp)
