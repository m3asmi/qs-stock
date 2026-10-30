# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class WizStockBarcodesReadPicking(models.TransientModel):
    _inherit = "wiz.stock.barcodes.read.picking"

    def action_done(self):
        res = super().action_done()
        if res:
            # The label goes with the confirmation of its line: stock_barcodes does not clean
            # the screen when it keeps its values for a line still pending.
            self.qs_gs1_expiration_date = False
            self.qs_gs1_lot_name = False
        return res
