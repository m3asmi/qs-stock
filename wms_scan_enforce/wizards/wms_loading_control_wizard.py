# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Choose an outgoing transfer and run its existing loading comparison."""

from odoo import _, fields, models
from odoo.exceptions import AccessError, UserError


class WmsLoadingControlWizard(models.TransientModel):
    _name = "wms.loading.control.wizard"
    _description = "Start a Loading Control"

    picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Outgoing Transfer",
        required=True,
        ondelete="cascade",
    )

    def action_run(self):
        self.ensure_one()
        if not self.env.user.has_group("stock.group_stock_user"):
            raise AccessError(_("Only stock users may start a loading control."))
        picking = self.picking_id
        picking.check_access("read")
        if picking.picking_type_code != "outgoing":
            raise UserError(_("Choose an outgoing transfer."))
        # The picking action checks the outbound request and reconciles the
        # discrepancies, including on a validated exit.
        return picking.action_wms_loading_control()
