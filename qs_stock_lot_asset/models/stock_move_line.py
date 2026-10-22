# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, models


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if any(line.state == "done" for line in lines):
            self._qs_invalidate_lot_sold()
        return lines

    def write(self, vals):
        done = any(line.state == "done" for line in self)
        res = super().write(vals)
        if done and self._qs_lot_sold_fields() & set(vals):
            self._qs_invalidate_lot_sold()
        return res

    def unlink(self):
        done = any(line.state == "done" for line in self)
        res = super().unlink()
        if done:
            self._qs_invalidate_lot_sold()
        return res

    @api.model
    def _qs_lot_sold_fields(self):
        """The fields of a done line that account.asset.qs_lot_sold reads."""
        return {"lot_id", "location_dest_id", "quantity", "date"}

    @api.model
    def _qs_invalidate_lot_sold(self):
        # qs_lot_sold is read from the done lines by a search: no dependency reaches it.
        self.env["account.asset"].invalidate_model(["qs_lot_sold"])
