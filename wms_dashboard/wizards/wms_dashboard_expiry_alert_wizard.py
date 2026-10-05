# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Wizard for the client "Produits proches péremption, produits périmés" alert
report — a single owner-scoped read of ``wms.pallet.lot``, never a recompute.

Always scoped to in-stock pallets (no toggle): an expiry alert on
shipped/depleted goods would not be actionable, so unlike the other two
wizards this one does not expose "only_in_stock".
"""
from odoo import fields, models


class WmsDashboardExpiryAlertWizard(models.TransientModel):
    """Select owner for the expiry alert report."""

    _name = "wms.dashboard.expiry.alert.wizard"
    _description = "Expiry Alert Report Wizard"

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        help="Filter lot lines for this owner/client.",
    )

    def _report_data(self):
        self.ensure_one()
        return {"owner_id": self.owner_id.id, "owner_name": self.owner_id.name}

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
