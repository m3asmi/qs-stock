# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, models
from odoo.fields import Domain

from .stock_lot import INVENTORY_KEY, RESERVING_KEY, cursor_marker


class StockQuant(models.Model):
    _inherit = "stock.quant"

    # The parent returns nothing: there is nothing to pass on.
    @api.depends("lot_id.qs_hold_state")
    def _compute_available_quantity(self):  # pylint: disable=missing-return
        super()._compute_available_quantity()
        for quant in self:
            if quant.lot_id and quant.lot_id.qs_hold_state != "available":
                quant.available_quantity = 0

    def _get_gather_domain(
        self, product_id, location_id, lot_id=None, package_id=None, owner_id=None, strict=False
    ):
        domain = super()._get_gather_domain(
            product_id, location_id, lot_id, package_id, owner_id, strict
        )
        # As product_expiry leaves out the lots past their removal date
        # (with_expiration), only while a move reserves.
        if self.env.cr.cache.get(RESERVING_KEY):
            domain &= Domain("lot_id", "=", False) | Domain(
                "lot_id.qs_hold_state", "=", "available"
            )
        return domain

    def _gather(
        self,
        product_id,
        location_id,
        lot_id=None,
        package_id=None,
        owner_id=None,
        strict=False,
        qty=0,
    ):
        quants = super()._gather(
            product_id, location_id, lot_id, package_id, owner_id, strict, qty
        )
        # With quants_cache in the context, _gather reads the cache and not the
        # domain: filter here too.
        if self.env.cr.cache.get(RESERVING_KEY):
            quants = quants.filtered(
                lambda q: not q.lot_id or q.lot_id.qs_hold_state == "available"
            )
        return quants

    def _apply_inventory(self, *args, **kwargs):
        # A real inventory count: its moves (built by _get_inventory_move_values,
        # is_inventory) may take a held lot to the inventory location. The
        # field alone proves nothing, any stock user can write it.
        with cursor_marker(self.env, INVENTORY_KEY, True):
            return super()._apply_inventory(*args, **kwargs)
