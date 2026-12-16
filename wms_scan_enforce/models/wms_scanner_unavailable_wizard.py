# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'assistant « Scanner indisponible » : le motif, obligatoire, puis la
déclaration posée sur le bon (``stock.picking._wms_declare_scanner_unavailable``)."""

from odoo import fields, models


class WmsScannerUnavailableWizard(models.TransientModel):
    _name = "wms.scanner.unavailable.wizard"
    _description = "Declare the Scanner Unavailable"

    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Transfer",
        required=True,
        readonly=True,
        ondelete="cascade",
    )
    reason = fields.Text(required=True)

    def action_declare(self):
        self.ensure_one()
        self.picking_id._wms_declare_scanner_unavailable(self.reason)
        return {"type": "ir.actions.act_window_close"}
