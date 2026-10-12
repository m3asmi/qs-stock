# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class WmsQuarantineRelease(models.TransientModel):
    _name = "wms.quarantine.release"
    _description = "Release a pallet from quarantine"

    pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Pallet",
        required=True,
        readonly=True,
        ondelete="cascade",
    )
    location_dest_id = fields.Many2one(
        comodel_name="stock.location",
        string="Release to",
        required=True,
        ondelete="cascade",
        domain="[('usage', '=', 'internal'), ('wms_is_relay_zone', '=', False)]",
        help="Internal storage location the pallet is moved to; never a relay zone.",
    )

    def action_release(self):
        self.ensure_one()
        picking = self.pallet_id._wms_release_quarantine(self.location_dest_id)
        return {
            "type": "ir.actions.act_window",
            "res_model": "stock.picking",
            "res_id": picking.id,
            "view_mode": "form",
            "target": "current",
        }
