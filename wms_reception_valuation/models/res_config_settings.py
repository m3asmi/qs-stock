# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_taux_assurance = fields.Float(
        related="company_id.wms_taux_assurance",
        readonly=False,
        string="Taux assurance (%)",
    )
    # Même forme que les destinataires des alertes de wms_stock_snapshot et de
    # wms_relay_zone : des ids res.partner séparés par des virgules dans
    # ir.config_parameter, réservés ici aux contacts d'utilisateurs internes.
    wms_missing_value_recipient_ids = fields.Many2many(
        "res.partner",
        "wms_missing_value_recipient_rel",
        "config_id",
        "partner_id",
        string="Missing Declared Value Digest Recipients",
        help="Internal users emailed each day with the overdue receptions that "
        "still have no declared value. Empty list: the digest goes to the "
        "logistics managers with an email, else to the company contact.",
    )

    @api.constrains("wms_missing_value_recipient_ids")
    def _check_wms_missing_value_recipient_ids(self):
        Picking = self.env["stock.picking"]
        for settings in self:
            partners = settings.wms_missing_value_recipient_ids
            outsiders = partners - Picking._wms_missing_value_internal_partners(
                partners
            )
            if outsiders:
                raise ValidationError(
                    _(
                        "Only contacts of internal users, with no portal user, "
                        "can receive the digest of receptions without a declared "
                        "value, which lists the receptions of every client: %s",
                        ", ".join(outsiders.mapped("display_name")),
                    )
                )

    @api.model
    def get_values(self):
        res = super().get_values()
        partners = self.env["stock.picking"]._wms_missing_value_configured_recipients()
        res["wms_missing_value_recipient_ids"] = [(6, 0, partners.ids)]
        return res

    # pylint: disable-next=missing-return  # set_values returns nothing
    def set_values(self):
        super().set_values()
        self.env["ir.config_parameter"].sudo().set_str(
            self.env["stock.picking"]._WMS_MISSING_VALUE_RECIPIENTS_PARAM,
            ",".join(
                str(partner_id)
                for partner_id in self.wms_missing_value_recipient_ids.ids
            ),
        )
