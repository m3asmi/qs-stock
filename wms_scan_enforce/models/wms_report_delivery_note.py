# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Validate active return evidence before rendering a delivery note."""

from odoo import models


class WmsReportDeliveryNote(models.AbstractModel):
    _inherit = "report.wms_reports.report_wms_delivery_note"

    def _get_report_values(self, docids, data=None):
        pickings = self.env["stock.picking"].browse(docids)
        pickings._wms_check_alternative_return_proof()
        return super()._get_report_values(docids, data=data)
