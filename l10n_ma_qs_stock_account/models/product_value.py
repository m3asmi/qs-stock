from odoo import api, models

from .res_company import METHOD_CHANGE_KEY


class ProductValue(models.Model):
    _inherit = "product.value"

    @api.model_create_multi
    def create(self, vals_list):
        # A corrected move value is replayed with the current cost method (stock_account
        # product_value.py:110-121, stock_move.py:362-373): refused before the last method change.
        # Checked on the created records, so a move given by default_move_id (the native
        # action_adjust_valuation, :238-247) is checked too; the error rolls the replay back.
        # A value without move (a cost change, product.py:213-239) replays the FIFO stack the same
        # way (product_value.py:113-120): its moves are checked too, except during the cost method
        # wizard's own replay.
        values = super().create(vals_list)
        if self.env.cr.cache.get(METHOD_CHANGE_KEY):
            return values
        moves = values.move_id
        for value in values.filtered(lambda v: not v.move_id):
            stack, _remaining = value.product_id._get_fifo_stack(value.lot_id, value.date)
            moves |= self.env["stock.move"].concat(*stack)
        moves._l10n_ma_stock_check_correctable()
        return values
