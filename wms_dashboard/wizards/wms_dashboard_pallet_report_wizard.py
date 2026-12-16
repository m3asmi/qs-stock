# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Wizard for the client "Situation stock / Palettes-cartons / Stock par lot"
report — a single owner-scoped read of ``wms.pallet``, never a recompute.
"""
from odoo import fields, models


class WmsDashboardPalletReportWizard(models.TransientModel):
    """Select clients and stock state for the pallet/lot situation report."""

    _name = "wms.dashboard.pallet.report.wizard"
    _inherit = ["wms.report.owner.filter"]
    _description = "Pallet / Lot Situation Report Wizard"

    owner_ids = fields.Many2many(
        comodel_name="res.partner",
        relation="wms_dashboard_pallet_report_wizard_owner_rel",
        column1="wizard_id",
        column2="partner_id",
        string="Clients (Owners)",
        help="Show the pallets of these clients only. Leave empty for all clients.",
    )
    only_in_stock = fields.Boolean(
        string="Uniquement en stock",
        default=True,
        help="Exclude shipped/depleted pallets — leave unchecked for a full "
        "historical listing.",
    )

    def _pallet_domain(self):
        self.ensure_one()
        owner_filter = self.env["wms.report.owner.filter"]
        domain = [
            ("company_id", "=", self.env.company.id),
            owner_filter._wms_owner_domain_term("owner_id", self.owner_ids),
        ]
        if self.only_in_stock:
            # Même base que le rapport : reçue et rangée, jamais un brouillon.
            domain.append(("state", "=", "stored"))
        return domain

    def _report_data(self):
        self.ensure_one()
        return {
            "owner_ids": self.owner_ids.ids,
            "only_in_stock": self.only_in_stock,
        }

    def action_print_pdf(self):
        self.ensure_one()
        data = self._report_data()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_pallet_situation"
        ).report_action(self, data=data)

    def action_print_xlsx(self):
        self.ensure_one()
        data = self._report_data()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_pallet_situation_xlsx"
        ).report_action(self, data=data)
