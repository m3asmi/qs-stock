# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import fields, models


class WmsReportStockWizard(models.TransientModel):
    """Wizard to select owner and date for the stock-by-client report."""

    _name = "wms.report.stock.wizard"
    _description = "Stock Report by Client Wizard"

    owner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Client (Owner)",
        required=True,
        help="Filter stock quantities for this owner/client.",
    )
    date = fields.Date(
        string="Stock Date",
        required=True,
        default=fields.Date.context_today,
        help="Show stock quantities as of this date.",
    )

    def action_print_pdf(self):
        self.ensure_one()
        data = {
            "owner_id": self.owner_id.id,
            "owner_name": self.owner_id.name,
            "date": self.date.isoformat(),
        }
        return self.env.ref(
            "wms_reports.action_report_wms_stock_by_client"
        ).report_action(self, data=data)

    def action_print_xlsx(self):
        self.ensure_one()
        data = {
            "owner_id": self.owner_id.id,
            "owner_name": self.owner_id.name,
            "date": self.date.isoformat(),
        }
        return self.env.ref(
            "wms_reports.action_report_wms_stock_by_client_xlsx"
        ).report_action(self, data=data)
