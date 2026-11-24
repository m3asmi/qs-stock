# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_oversize_recipient_ids = fields.Many2many(
        "res.partner",
        "wms_oversize_recipient_rel",
        "config_id",
        "partner_id",
        string="Oversized Pallet Digest Recipients",
        help="Internal users who receive the daily digest of oversized pallets. "
        "Empty list: no digest is sent.",
    )

    @api.constrains("wms_oversize_recipient_ids")
    def _check_wms_oversize_recipient_ids(self):
        Control = self.env["wms.reception.control"]
        for settings in self:
            partners = settings.wms_oversize_recipient_ids
            outsiders = partners - Control._wms_oversize_internal_partners(partners)
            if outsiders:
                raise ValidationError(
                    _(
                        "Only contacts of internal users, with no portal user, "
                        "can receive the oversized pallet digest: %s",
                        ", ".join(outsiders.mapped("display_name")),
                    )
                )

    @api.model
    def get_values(self):
        values = super().get_values()
        partners = self.env[
            "wms.reception.control"
        ]._wms_oversize_configured_recipients()
        values["wms_oversize_recipient_ids"] = [(6, 0, partners.ids)]
        return values

    # pylint: disable-next=missing-return  # set_values returns nothing
    def set_values(self):
        super().set_values()
        self.env["ir.config_parameter"].sudo().set_str(
            self.env["wms.reception.control"]._WMS_OVERSIZE_RECIPIENTS_PARAM,
            ",".join(str(partner_id) for partner_id in self.wms_oversize_recipient_ids.ids),
        )
