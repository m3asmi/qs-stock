# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    """Expose les destinataires de l'alerte de dépassement de forfait.

    Le choix des destinataires est une décision métier : la direction et le
    commercial changent, l'administrateur système non. Le paramètre
    `wms_stock_snapshot.alert_recipient_ids` existait déjà et restait hors de
    portée de l'utilisateur ; cet écran lui rend la main sans changer le format
    stocké, ni le repli sur le partenaire de la société quand la liste est vide.
    """

    _inherit = "res.config.settings"

    wms_alert_recipient_ids = fields.Many2many(
        "res.partner",
        string="Destinataires de l'alerte de dépassement",
        help="Contacts prévenus par courriel quand un client dépasse son seuil "
        "forfaitaire. Liste vide : l'alerte part au contact de la société.",
    )

    def _wms_alert_param(self):
        return self.env["wms.stock.snapshot"].ALERT_RECIPIENTS_PARAM

    @api.model
    def get_values(self):
        res = super().get_values()
        raw = (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param(self._wms_alert_param(), "")
            or ""
        )
        # Même lecture tolérante que le modèle : séparateur virgule ou
        # point-virgule, jetons non numériques ignorés, contacts supprimés écartés.
        ids = [int(tok) for tok in raw.replace(";", ",").split(",") if tok.strip().isdigit()]
        partners = self.env["res.partner"].browse(ids).exists()
        res["wms_alert_recipient_ids"] = [(6, 0, partners.ids)]
        return res

    def set_values(self):
        super().set_values()
        self.env["ir.config_parameter"].sudo().set_param(
            self._wms_alert_param(),
            ",".join(str(partner_id) for partner_id in self.wms_alert_recipient_ids.ids),
        )
