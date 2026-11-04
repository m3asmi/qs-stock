from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    # Odoo 20 ne recopie sur un champ relié ni le domaine écrit en texte de la source ni son
    # check_company : on les redit.
    l10n_ma_inventory_gain_account_id = fields.Many2one(
        related="company_id.l10n_ma_inventory_gain_account_id", readonly=False, check_company=True,
        domain="[('account_type', 'in', ('income', 'income_other'))]")
    l10n_ma_stock_dormant_days = fields.Integer(
        related="company_id.l10n_ma_stock_dormant_days", readonly=False)
