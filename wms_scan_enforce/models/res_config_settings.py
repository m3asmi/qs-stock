# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Destinataires du relevé des sorties bloquées faute de scan.

Même forme que les destinataires des alertes de ``wms_stock_snapshot`` et de
``wms_relay_zone`` : des ids ``res.partner`` séparés par des virgules dans
``ir.config_parameter``, exposés en many2many dans les paramètres d'Inventaire.
Seuls les contacts d'utilisateurs internes sont acceptés : le relevé nomme les
sorties de tous les clients.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_unscanned_recipient_ids = fields.Many2many(
        "res.partner",
        "wms_unscanned_recipient_rel",
        "config_id",
        "partner_id",
        string="Unscanned Outbound Digest Recipients",
        help="Internal users emailed each day with the overdue outbound transfers "
        "that still have unscanned lines. Empty list: the digest goes to the "
        "logistics coordinators with an email, else to the company contact.",
    )

    @api.constrains("wms_unscanned_recipient_ids")
    def _check_wms_unscanned_recipient_ids(self):
        Picking = self.env["stock.picking"]
        for settings in self:
            partners = settings.wms_unscanned_recipient_ids
            outsiders = partners - Picking._wms_unscanned_internal_partners(partners)
            if outsiders:
                raise ValidationError(
                    _(
                        "Only contacts of internal users, with no portal user, "
                        "can receive the digest of unscanned outbound transfers, "
                        "which lists the transfers of every client: %s",
                        ", ".join(outsiders.mapped("display_name")),
                    )
                )

    @api.model
    def get_values(self):
        res = super().get_values()
        partners = self.env["stock.picking"]._wms_unscanned_configured_recipients()
        res["wms_unscanned_recipient_ids"] = [(6, 0, partners.ids)]
        return res

    # pylint: disable-next=missing-return  # set_values returns nothing
    def set_values(self):
        super().set_values()
        self.env["ir.config_parameter"].sudo().set_str(
            self.env["stock.picking"]._WMS_UNSCANNED_RECIPIENTS_PARAM,
            ",".join(
                str(partner_id) for partner_id in self.wms_unscanned_recipient_ids.ids
            ),
        )
