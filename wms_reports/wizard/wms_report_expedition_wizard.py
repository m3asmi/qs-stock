# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class WmsReportExpeditionWizard(models.TransientModel):
    """Wizard to select owner and date range for the expedition report."""

    _name = "wms.report.expedition.wizard"
    _inherit = ["wms.report.owner.filter"]
    _description = "Expedition Report by Client Wizard"

    owner_ids = fields.Many2many(
        comodel_name="res.partner",
        relation="wms_report_expedition_wizard_owner_rel",
        column1="wizard_id",
        column2="partner_id",
        string="Clients (Owners)",
        help="Show the outgoing moves of these clients only. Leave empty for all clients.",
    )
    date_from = fields.Date(
        string="From Date",
        required=True,
        default=fields.Date.context_today,
    )
    date_to = fields.Date(
        string="To Date",
        required=True,
        default=fields.Date.context_today,
    )

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for wizard in self:
            if wizard.date_from and wizard.date_to and wizard.date_from > wizard.date_to:
                raise ValidationError(
                    self.env._("'From Date' must be earlier than or equal to 'To Date'.")
                )

    def _report_data(self):
        self.ensure_one()
        return {
            "owner_ids": self.owner_ids.ids,
            "date_from": self.date_from.isoformat(),
            "date_to": self.date_to.isoformat(),
        }

    def action_print_pdf(self):
        self.ensure_one()
        data = self._report_data()
        return self.env.ref(
            "wms_reports.action_report_wms_expedition_by_client"
        ).report_action(self, data=data)

    def action_print_xlsx(self):
        self.ensure_one()
        data = self._report_data()
        return self.env.ref(
            "wms_reports.action_report_wms_expedition_by_client_xlsx"
        ).report_action(self, data=data)
