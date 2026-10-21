# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import _, api, models
from odoo.exceptions import ValidationError
from odoo.tools import float_compare

from .contract_line import WMS_RISK_COVERAGE_QTY_TYPES


class ContractContract(models.Model):
    _inherit = "contract.contract"

    @api.constrains("x_wms_validation_state")
    def _check_wms_amount_lines_priced(self):
        """Un contrat soumis ou approuvé ne garde pas une ligne de couverture
        ou de forfait enregistrée avant la règle du prix 1 avec un autre prix."""
        self.with_context(
            active_test=False
        ).contract_line_ids._wms_check_amount_line_price()

    @api.constrains("wms_risk_coverage_rate", "x_wms_validation_state")
    def _check_wms_risk_coverage_rate_billable(self):
        """Un contrat qui facture la couverture du risque a un taux positif.

        À zéro, le mois ne facture aucune couverture et ses palettes restent à
        facturer : le premier taux posé ensuite les facturerait en retard, à ce
        nouveau taux. Vérifié à l'écriture du taux, à son recalcul par un
        changement de société, à l'approbation, et quand une ligne de couverture
        apparaît (``contract.line``).
        """
        for contract in self:
            rate = contract.wms_risk_coverage_rate
            if float_compare(rate, 0.0, precision_digits=4) > 0:
                continue
            # Une ligne d'un contrat archivé est inactive : elle facturerait de
            # nouveau à sa réactivation.
            if contract.with_context(active_test=False).contract_line_ids.filtered(
                lambda line: line.qty_type in WMS_RISK_COVERAGE_QTY_TYPES
                and not line.is_canceled
            ):
                raise ValidationError(
                    _(
                        "Contract '%(contract)s' bills risk coverage: its risk "
                        "coverage rate must be greater than zero.",
                        contract=contract.name or "",
                    )
                )
