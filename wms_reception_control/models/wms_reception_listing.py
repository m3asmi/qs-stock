# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import _, fields, models


class WmsReceptionListing(models.Model):
    """Le listing mène à ses fiches de contrôle, comme à sa réception."""

    _inherit = "wms.reception.listing"

    wms_control_count = fields.Integer(
        string="Control Sheets",
        compute="_compute_wms_control_count",
    )

    def _compute_wms_control_count(self):
        counts = {
            listing.id: count
            for listing, count in self.env["wms.reception.control"]._read_group(
                [("listing_id", "in", self.ids)], ["listing_id"], ["__count"]
            )
        }
        for listing in self:
            listing.wms_control_count = counts.get(listing.id, 0)

    def action_wms_open_controls(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Control Sheets"),
            "res_model": "wms.reception.control",
            "view_mode": "list,form",
            "domain": [("listing_id", "=", self.id)],
        }
