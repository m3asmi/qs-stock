# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Wizard for the client "Inventaire fin de mois" report — a read of
``wms.pallet.lot`` for the clients chosen (all when none), never a recompute.
"""
from odoo import fields, models


class WmsDashboardMonthEndWizard(models.TransientModel):
    """Select clients and stock state for the month-end inventory report."""

    _name = "wms.dashboard.month.end.wizard"
    _inherit = ["wms.report.owner.filter"]
    _description = "Month-End Inventory Report Wizard"

    owner_ids = fields.Many2many(
        comodel_name="res.partner",
        relation="wms_dashboard_month_end_wizard_owner_rel",
        column1="wizard_id",
        column2="partner_id",
        string="Clients (Owners)",
        help="Show the lot lines of these clients only. Leave empty for all clients.",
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
            "owner_ids": self.owner_ids.ids,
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
