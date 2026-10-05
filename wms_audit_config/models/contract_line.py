# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import models


class ContractLine(models.Model):
    """Câble la Règle fin de mois sur le jour métier (INV-135, TASK-085).

    ``wms_3pl_billing`` seul retombe sur le jour calendaire UTC naïf ; avec ce
    module installé, la coupure de jour utilisée par
    ``_compute_late_entry_qty`` passe par ``res.company.wms_business_day``
    (fuseau de clôture). Aucune formule de montant ne change : seule la
    journée à laquelle une réception est rattachée peut différer d'un jour
    autour de minuit local.
    """

    _inherit = "contract.line"

    def _wms_business_day_of(self, timestamp):
        self.ensure_one()
        company = self.contract_id.company_id or self.env.company
        return company.wms_business_day(timestamp)
