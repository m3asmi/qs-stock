# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResConfigSettings(models.TransientModel):
    """Expose les destinataires de l'alerte de dépassement de forfait.

    Le choix des destinataires est une décision métier : la direction et le
    commercial changent, l'administrateur système non. Le paramètre
    `wms_stock_snapshot.alert_recipient_ids` existait déjà et restait hors de
    portée de l'utilisateur ; cet écran lui rend la main sans changer le format
    stocké, ni le repli sur le partenaire de la société quand la liste est vide.

    Les destinataires de l'alerte DLC (`wms_stock_snapshot.dlc_recipient_ids`)
    se règlent de la même façon, réservés aux contacts d'utilisateurs internes.
    """

    _inherit = "res.config.settings"

    wms_alert_recipient_ids = fields.Many2many(
        "res.partner",
        string="Destinataires de l'alerte de dépassement",
        help="Contacts prévenus par courriel quand un client dépasse son seuil "
        "forfaitaire. Liste vide : l'alerte part au contact de la société.",
    )
    # Table nommée : le nom implicite est déjà celui du champ ci-dessus.
    wms_dlc_recipient_ids = fields.Many2many(
        "res.partner",
        "wms_dlc_recipient_rel",
        "config_id",
        "partner_id",
        string="Expiry Alert Recipients",
        help="Internal users emailed about each lot that expires within the "
        "expiry alert threshold. Empty list: the alert goes to the warehouse "
        "contact, else to the company contact.",
    )
    wms_dlc_alert_days = fields.Integer(
        string="Expiry Alert Threshold (days)",
        help="A lot on a pallet still in stock is alerted when its expiry date "
        "falls within this number of days, expired lots included.",
    )

    def _wms_alert_param(self):
        return self.env["wms.stock.snapshot"].ALERT_RECIPIENTS_PARAM

    @api.constrains("wms_dlc_alert_days")
    def _check_wms_dlc_alert_days(self):
        max_days = self.env["wms.stock.snapshot"].MAX_DLC_DAYS
        for settings in self:
            if not 1 <= settings.wms_dlc_alert_days <= max_days:
                raise ValidationError(
                    _(
                        "The expiry alert threshold must be between 1 and %s days.",
                        max_days,
                    )
                )

    @api.constrains("wms_dlc_recipient_ids")
    def _check_wms_dlc_recipient_ids(self):
        Snapshot = self.env["wms.stock.snapshot"]
        for settings in self:
            partners = settings.wms_dlc_recipient_ids
            outsiders = partners - Snapshot._wms_internal_partners(partners)
            if outsiders:
                raise ValidationError(
                    _(
                        "Only contacts of internal users, with no portal user, "
                        "can receive the expiry alert, which reports the lots of "
                        "every client: %s",
                        ", ".join(outsiders.mapped("display_name")),
                    )
                )

    @api.model
    def get_values(self):
        res = super().get_values()
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_str(self._wms_alert_param(), "")
            or ""
        )
        # Même lecture tolérante que le modèle : séparateur virgule ou
        # point-virgule, jetons non numériques ignorés, contacts supprimés écartés.
        ids = [int(tok) for tok in raw.replace(";", ",").split(",") if tok.strip().isdigit()]
        partners = self.env["res.partner"].browse(ids).exists()
        res["wms_alert_recipient_ids"] = [(6, 0, partners.ids)]
        dlc_partners = self.env["wms.stock.snapshot"]._dlc_configured_recipients()
        res["wms_dlc_recipient_ids"] = [(6, 0, dlc_partners.ids)]
        res["wms_dlc_alert_days"] = self.env["wms.stock.snapshot"]._dlc_alert_days()
        return res

    # pylint: disable-next=missing-return  # set_values returns nothing
    def set_values(self):
        super().set_values()
        self.env["ir.config_parameter"].sudo().set_str(
            self._wms_alert_param(),
            ",".join(str(partner_id) for partner_id in self.wms_alert_recipient_ids.ids),
        )
        self.env["ir.config_parameter"].sudo().set_str(
            self.env["wms.stock.snapshot"].DLC_RECIPIENTS_PARAM,
            ",".join(str(partner_id) for partner_id in self.wms_dlc_recipient_ids.ids),
        )
        self.env["ir.config_parameter"].sudo().set_str(
            self.env["wms.stock.snapshot"].DLC_DAYS_PARAM, str(self.wms_dlc_alert_days)
        )
