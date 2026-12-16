# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Wizard for the client "Situation DLC" report — a single owner-scoped read of
``wms.pallet.lot``, never a recompute.
"""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class WmsDashboardDlcWizard(models.TransientModel):
    """Select clients, horizon, reference day and stock state for the DLC situation."""

    _name = "wms.dashboard.dlc.wizard"
    _inherit = ["wms.report.owner.filter"]
    _description = "DLC Situation Report Wizard"

    owner_ids = fields.Many2many(
        comodel_name="res.partner",
        relation="wms_dashboard_dlc_wizard_owner_rel",
        column1="wizard_id",
        column2="partner_id",
        string="Clients (Owners)",
        help="Show the lot lines of these clients only. Leave empty for all clients.",
    )
    horizon_months = fields.Integer(
        string="Horizon (months)",
        default=3,
        help="Lists the lots whose expiry date falls on or before the reference "
        "date plus this number of calendar months, expired lots included.",
    )
    reference_date = fields.Date(
        default=lambda self: fields.Date.context_today(self),
        help="The day the horizon is counted from. Defaults to today, "
        "in the time zone of the user.",
    )
    only_in_stock = fields.Boolean(
        string="Uniquement en stock",
        default=True,
        help="Exclude shipped/depleted pallets — leave unchecked for a full "
        "historical listing.",
    )

    @api.constrains("horizon_months")
    def _check_horizon_months(self):
        # 0 = jusqu'au jour de référence (DLC dépassées et du jour).
        if any(wizard.horizon_months < 0 for wizard in self):
            raise ValidationError(_("The horizon cannot be negative."))

    def _report_data(self):
        self.ensure_one()
        return {
            "owner_ids": self.owner_ids.ids,
            "horizon_months": self.horizon_months,
            "reference_date": fields.Date.to_string(self.reference_date),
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
