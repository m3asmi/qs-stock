from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def _get_account_move_line_vals(self):
        # Perpetual valuation: a surplus found at the inventory comes from the inventory location
        # and Odoo credits that location's account, the shortage account under 658 (stock_move.py:
        # 296-312). With a surplus account set (under 758, D-10), the surplus is credited there, for
        # a company of the `ma` chart only (invariant 1).
        vals_list = super()._get_account_move_line_vals()
        company = self.company_id
        gain = company.l10n_ma_inventory_gain_account_id
        source = self.location_id
        if company.chart_template == "ma" and gain and source.usage == "inventory" and source.valuation_account_id:
            for vals in vals_list:
                if vals["account_id"] == source.valuation_account_id.id:
                    vals["account_id"] = gain.id
        return vals_list
