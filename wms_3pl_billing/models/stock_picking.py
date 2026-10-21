# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import api, models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    @api.depends("wms_pallet_ids.risk_coverage_amount")
    def _compute_wms_montant_assurance(self):
        """L'assurance estimée suit la couverture de ses palettes, que la
        facturation recalcule au taux du contrat sans toucher leur valeur
        déclarée : ``wms_reception_valuation``, qui ne dépend pas de ce
        module, ne peut pas nommer ce champ dans ses dépendances."""
        return super()._compute_wms_montant_assurance()
