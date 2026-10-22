# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from contextlib import contextmanager

from odoo import _, api, models
from odoo.exceptions import UserError

# Fields of a reservation move that decide what the commitment holds. The
# state stays open, and its reserved lines change through _free_reservation:
# Odoo frees a reservation itself when an inventory count finds less stock.
_HELD_MOVE_FIELDS = {
    "location_dest_id",
    "location_id",
    "product_id",
    "product_uom_qty",
    "restrict_lot_id",
    "uom_id",
}
# Fields of a reserved line of such a move.
_HELD_LINE_FIELDS = {
    "location_id",
    "lot_id",
    "move_id",
    "owner_id",
    "package_id",
    "product_id",
    "quantity",
    "uom_id",
}
# Marks Odoo's own paths on the cursor: its freeing of a reservation the stock
# no longer covers, and its re-reservation of waiting moves afterwards.
_FREEING_KEY = "qs_stock_reservation.freeing"


@contextmanager
def _odoo_own_path(cr):
    # On the cursor, out of reach of a caller's context.
    outer = cr.cache.get(_FREEING_KEY)
    cr.cache[_FREEING_KEY] = True
    try:
        yield
    finally:
        cr.cache[_FREEING_KEY] = outer


class StockReservation(models.Model):
    _inherit = "stock.reservation"

    @api.model
    def _qs_check_not_committed(self, moves):
        """Refuse, except to the superuser, a change to a reservation held by
        a stock commitment: the commitment releases it, after its author or
        administrator check."""
        if self.env.su or not moves:
            return
        line = (
            self.env["qs.stock.commitment.line"]
            .sudo()
            .search([("reservation_id.move_id", "in", moves.ids)], limit=1)
        )
        if line:
            raise UserError(
                _(
                    "This reservation belongs to the stock commitment %(name)s: "
                    "release or cancel the commitment instead.",
                    name=line.commitment_id.name,
                )
            )

    def release_reserve(self):
        self._qs_check_not_committed(self.move_id)
        return super().release_reserve()

    def reserve(self):
        self._qs_check_not_committed(self.move_id)
        return super().reserve()

    def write(self, vals):
        self._qs_check_not_committed(self.move_id)
        return super().write(vals)

    def unlink(self):
        self._qs_check_not_committed(self.move_id)
        return super().unlink()


class StockMove(models.Model):
    _inherit = "stock.move"

    def write(self, vals):
        if _HELD_MOVE_FIELDS.intersection(vals):
            self.env["stock.reservation"]._qs_check_not_committed(self)
        return super().write(vals)

    def _action_cancel(self):
        self.env["stock.reservation"]._qs_check_not_committed(self)
        return super()._action_cancel()

    def unlink(self):
        self.env["stock.reservation"]._qs_check_not_committed(self)
        return super().unlink()

    def _trigger_assign(self):
        # After a receipt, a count or a production, Odoo reserves the waiting
        # moves again as the current user: a commitment short of stock gets
        # back what it can, never more than its move's quantity.
        with _odoo_own_path(self.env.cr):
            return super()._trigger_assign()


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.cr.cache.get(_FREEING_KEY):
            moves = self.env["stock.move"].browse(
                {vals["move_id"] for vals in vals_list if vals.get("move_id")}
            )
            self.env["stock.reservation"]._qs_check_not_committed(moves)
        return super().create(vals_list)

    def write(self, vals):
        if _HELD_LINE_FIELDS.intersection(vals):
            self._qs_check_not_committed()
        return super().write(vals)

    def unlink(self):
        self._qs_check_not_committed()
        return super().unlink()

    def _qs_check_not_committed(self):
        # Odoo itself frees a reservation the stock no longer covers, and
        # reserves the waiting moves again (_odoo_own_path).
        if self.env.cr.cache.get(_FREEING_KEY):
            return
        self.env["stock.reservation"]._qs_check_not_committed(self.move_id)

    def _free_reservation(self, *args, **kwargs):
        with _odoo_own_path(self.env.cr):
            moves = super()._free_reservation(*args, **kwargs)
        # Odoo reserved the freed moves again where it could: a commitment
        # still short of its quantity says so instead of staying silent.
        lines = (
            self.env["qs.stock.commitment.line"]
            .sudo()
            .search([("reservation_id.move_id", "in", moves.ids), ("state", "=", "committed")])
        )
        lines._qs_notify_freed_reservation()
        return moves
