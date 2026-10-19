from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    l10n_ma_inventory_gain_account_id = fields.Many2one(
        related="company_id.l10n_ma_inventory_gain_account_id", readonly=False)
    l10n_ma_stock_dormant_days = fields.Integer(
        related="company_id.l10n_ma_stock_dormant_days", readonly=False)
