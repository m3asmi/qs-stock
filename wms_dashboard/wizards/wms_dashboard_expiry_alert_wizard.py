# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Wizard for the client "Produits proches péremption, produits périmés" alert
report — a read of ``wms.pallet.lot`` for the clients chosen (all when none),
never a recompute.

Always scoped to in-stock pallets (no toggle): an expiry alert on
shipped/depleted goods would not be actionable, so unlike the other two
wizards this one does not expose "only_in_stock".
"""
from odoo import fields, models


class WmsDashboardExpiryAlertWizard(models.TransientModel):
    """Select the clients for the expiry alert report."""

    _name = "wms.dashboard.expiry.alert.wizard"
    _inherit = ["wms.report.owner.filter"]
    _description = "Expiry Alert Report Wizard"

    owner_ids = fields.Many2many(
        comodel_name="res.partner",
        relation="wms_dashboard_expiry_alert_wizard_owner_rel",
        column1="wizard_id",
        column2="partner_id",
        string="Clients (Owners)",
        help="Show the lot lines of these clients only. Leave empty for all clients.",
    )

    def _report_data(self):
        self.ensure_one()
        return {"owner_ids": self.owner_ids.ids}

    def action_print_pdf(self):
        self.ensure_one()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_expiry_alert"
        ).report_action(self, data=self._report_data())

    def action_print_xlsx(self):
        self.ensure_one()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_expiry_alert_xlsx"
        ).report_action(self, data=self._report_data())
