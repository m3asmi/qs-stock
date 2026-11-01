# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Réglages de l'alerte de stagnation en zone relais.

Les deux valeurs vivent dans ``ir.config_parameter`` et non sur ``res.company``
— c'est le patron déjà suivi par l'alerte de dépassement de seuil de
``wms_stock_snapshot``, et les deux alertes se règlent ainsi au même endroit et
de la même manière.
"""

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    wms_relay_stagnation_days = fields.Integer(
        string="Seuil de stagnation en zone relais (jours)",
        help="Au-delà de ce nombre de jours passés en zone relais, une palette "
        "est signalée comme stagnante par la revue quotidienne, et la revue "
        "est envoyée aux destinataires ci-dessous.",
    )
    wms_relay_stagnation_recipient_ids = fields.Many2many(
        "res.partner",
        "wms_relay_stagnation_recipient_rel",
        "config_id",
        "partner_id",
        string="Destinataires de l'alerte de stagnation",
        help="Chef d'entrepôt et toute personne à prévenir. Liste vide : "
        "l'alerte part au contact de la société.",
    )

    def _wms_relay_days_param(self):
        return self.env["wms.relay.review"].STAGNATION_DAYS_PARAM

    def _wms_relay_recipients_param(self):
        return self.env["wms.relay.review"].STAGNATION_RECIPIENTS_PARAM

    @api.constrains("wms_relay_stagnation_days")
    def _check_wms_relay_stagnation_days(self):
        """Un seuil nul rendrait stagnante toute palette dès son entrée."""
        for settings in self:
            if settings.wms_relay_stagnation_days < 1:
                raise ValidationError(
                    _(
                        "Le seuil de stagnation en zone relais doit valoir au "
                        "moins un jour : à zéro, toute palette qui entre en "
                        "zone relais serait signalée aussitôt."
                    )
                )

    @api.model
    def get_values(self):
        res = super().get_values()
        Review = self.env["wms.relay.review"]
        params = self.env["ir.config_parameter"].sudo()
        res["wms_relay_stagnation_days"] = Review._wms_stagnation_days()
        raw = params.get_str(self._wms_relay_recipients_param(), "") or ""
        ids = [
            int(tok)
            for tok in raw.replace(";", ",").split(",")
            if tok.strip().isdigit()
        ]
        partners = self.env["res.partner"].browse(ids).exists()
        res["wms_relay_stagnation_recipient_ids"] = [(6, 0, partners.ids)]
        return res

    # pylint: disable-next=missing-return  # set_values returns nothing
    def set_values(self):
        super().set_values()
        params = self.env["ir.config_parameter"].sudo()
        params.set_str(
            self._wms_relay_days_param(), str(self.wms_relay_stagnation_days)
        )
        params.set_str(
            self._wms_relay_recipients_param(),
            ",".join(str(pid) for pid in self.wms_relay_stagnation_recipient_ids.ids),
        )
