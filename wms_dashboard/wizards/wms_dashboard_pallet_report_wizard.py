# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Wizard for the client "Situation stock / Palettes-cartons / Stock par lot"
report — a single owner-scoped read of ``wms.pallet``, never a recompute.
"""
from odoo import fields, models


class WmsDashboardPalletReportWizard(models.TransientModel):
    """Select owner and stock state for the pallet/lot situation report."""

    _name = "wms.dashboard.pallet.report.wizard"
    _description = "Pallet / Lot Situation Report Wizard"

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        help="Filter pallets for this owner/client.",
    )
    only_in_stock = fields.Boolean(
        string="Uniquement en stock",
        default=True,
        help="Exclude shipped/depleted pallets — leave unchecked for a full "
        "historical listing.",
    )

    def _pallet_domain(self):
        self.ensure_one()
        domain = [("owner_id", "=", self.owner_id.id)]
        if self.only_in_stock:
            # Même base que le rapport : reçue et rangée, jamais un brouillon.
            domain.append(("state", "=", "stored"))
        return domain

    def action_print_pdf(self):
        self.ensure_one()
        data = {
            "owner_id": self.owner_id.id,
            "owner_name": self.owner_id.name,
            "only_in_stock": self.only_in_stock,
        }
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_pallet_situation"
        ).report_action(self, data=data)

    def action_print_xlsx(self):
        self.ensure_one()
        data = {
            "owner_id": self.owner_id.id,
            "owner_name": self.owner_id.name,
            "only_in_stock": self.only_in_stock,
        }
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_pallet_situation_xlsx"
        ).report_action(self, data=data)
