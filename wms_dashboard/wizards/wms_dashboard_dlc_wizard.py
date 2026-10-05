# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Wizard for the client "Situation DLC" report — a single owner-scoped read of
``wms.pallet.lot``, never a recompute.
"""
from odoo import fields, models


class WmsDashboardDlcWizard(models.TransientModel):
    """Select owner and stock state for the DLC situation report."""

    _name = "wms.dashboard.dlc.wizard"
    _description = "DLC Situation Report Wizard"

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        help="Filter lot lines for this owner/client.",
    )
    only_in_stock = fields.Boolean(
        string="Uniquement en stock",
        default=True,
        help="Exclude shipped/depleted pallets — leave unchecked for a full "
        "historical listing.",
    )

    def _report_data(self):
        self.ensure_one()
        return {
            "owner_id": self.owner_id.id,
            "owner_name": self.owner_id.name,
            "only_in_stock": self.only_in_stock,
        }

    def action_print_pdf(self):
        self.ensure_one()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_dlc_situation"
        ).report_action(self, data=self._report_data())

    def action_print_xlsx(self):
        self.ensure_one()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_dlc_situation_xlsx"
        ).report_action(self, data=self._report_data())
