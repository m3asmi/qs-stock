# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Destinataires des refus en zone interdite, dans les réglages d'inventaire.

Même forme que les destinataires de l'alerte de stagnation (``wms_relay_zone``) :
des ids ``res.partner`` séparés par des virgules dans ``ir.config_parameter``,
exposés en many2many. Seuls les contacts d'utilisateurs internes sont acceptés :
le relevé nomme les marchandises de plusieurs clients.
"""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Command


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_zone_refusal_recipient_ids = fields.Many2many(
        "res.partner",
        "wms_zone_refusal_recipient_rel",
        "config_id",
        "partner_id",
        string="Forbidden Zone Refusal Recipients",
        help="Internal users told once a day of the moves refused into a forbidden "
        "zone. Empty list: the notice goes to the company contact.",
    )

    @api.constrains("wms_zone_refusal_recipient_ids")
    def _check_wms_zone_refusal_recipient_ids(self):
        Refusal = self.env["wms.zone.refusal"]
        for settings in self:
            partners = settings.wms_zone_refusal_recipient_ids
            outsiders = partners - Refusal._wms_internal_partners(partners)
            if outsiders:
                raise ValidationError(
                    _(
                        "Only contacts of internal users can receive the forbidden "
                        "zone refusals, since the digest names several clients' "
                        "goods: %s",
                        ", ".join(outsiders.mapped("display_name")),
                    )
                )

    @api.model
    def get_values(self):
        res = super().get_values()
        partners = self.env["wms.zone.refusal"]._wms_refusal_configured_recipients()
        res["wms_zone_refusal_recipient_ids"] = [Command.set(partners.ids)]
        return res

    # pylint: disable-next=missing-return  # set_values returns nothing
    def set_values(self):
        super().set_values()
        partner_ids = self.wms_zone_refusal_recipient_ids.ids
        self.env["ir.config_parameter"].sudo().set_str(
            self.env["wms.zone.refusal"].RECIPIENTS_PARAM,
            ",".join(str(partner_id) for partner_id in partner_ids),
        )
