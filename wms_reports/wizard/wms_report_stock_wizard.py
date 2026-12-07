# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import fields, models


class WmsReportStockWizard(models.TransientModel):
    """Wizard to select owner and date for the stock-by-client report."""

    _name = "wms.report.stock.wizard"
    _inherit = ["wms.report.owner.filter"]
    _description = "Stock Report by Client Wizard"

    owner_ids = fields.Many2many(
        comodel_name="res.partner",
        relation="wms_report_stock_wizard_owner_rel",
        column1="wizard_id",
        column2="partner_id",
        string="Clients (Owners)",
        help="Show stock quantities of these clients only. Leave empty for all clients.",
    )
    date = fields.Date(
        string="Stock Date",
        required=True,
        default=fields.Date.context_today,
        help="Show stock quantities as of this date.",
    )

    def _report_data(self):
        self.ensure_one()
        return {
            "owner_ids": self.owner_ids.ids,
            "date": self.date.isoformat(),
        }

    def action_print_pdf(self):
        self.ensure_one()
        data = self._report_data()
        return self.env.ref(
            "wms_reports.action_report_wms_stock_by_client"
        ).report_action(self, data=data)

    def action_print_xlsx(self):
        self.ensure_one()
        data = self._report_data()
        return self.env.ref(
            "wms_reports.action_report_wms_stock_by_client_xlsx"
        ).report_action(self, data=data)
