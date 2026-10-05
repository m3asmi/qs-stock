# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class WmsReportExpeditionWizard(models.TransientModel):
    """Wizard to select owner and date range for the expedition report."""

    _name = "wms.report.expedition.wizard"
    _description = "Expedition Report by Client Wizard"

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        help="Filter outgoing moves for this owner/client.",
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

    def action_print_pdf(self):
        self.ensure_one()
        data = {
            "owner_id": self.owner_id.id,
            "owner_name": self.owner_id.name,
            "date_from": self.date_from.isoformat(),
            "date_to": self.date_to.isoformat(),
        }
        return self.env.ref(
            "wms_reports.action_report_wms_expedition_by_client"
        ).report_action(self, data=data)

    def action_print_xlsx(self):
        self.ensure_one()
        data = {
            "owner_id": self.owner_id.id,
            "owner_name": self.owner_id.name,
            "date_from": self.date_from.isoformat(),
            "date_to": self.date_to.isoformat(),
        }
        return self.env.ref(
            "wms_reports.action_report_wms_expedition_by_client_xlsx"
        ).report_action(self, data=data)
