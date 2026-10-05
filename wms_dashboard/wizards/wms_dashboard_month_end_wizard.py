# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Wizard for the client "Inventaire fin de mois" report — a single owner-scoped
read of ``wms.pallet.lot``, never a recompute.
"""
from odoo import fields, models


class WmsDashboardMonthEndWizard(models.TransientModel):
    """Select owner and stock state for the month-end inventory report."""

    _name = "wms.dashboard.month.end.wizard"
    _description = "Month-End Inventory Report Wizard"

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
            "wms_dashboard.action_report_wms_dashboard_month_end"
        ).report_action(self, data=self._report_data())

    def action_print_xlsx(self):
        self.ensure_one()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_month_end_xlsx"
        ).report_action(self, data=self._report_data())
