# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, models
from odoo.exceptions import UserError

from .stock_lot import INVENTORY_KEY, OPERATION_KEY

# Fields that put a held lot on a line, or move or validate it.
_GUARDED_FIELDS = {"lot_id", "location_id", "move_id", "quantity", "picked"}
# Fields whose change on a done line updates the quants (stock.move.line.write).
_DONE_QUANT_FIELDS = {
    "quantity",
    "lot_id",
    "location_id",
    "location_dest_id",
    "package_id",
    "result_package_id",
    "owner_id",
    "uom_id",
    "quant_id",
}
# Fields that change the locations of a line.
_LOCATION_FIELDS = {"location_id", "location_dest_id", "quant_id"}


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        # A line created done updates the quants at once.
        lines._qs_check_lot_hold()
        lines._qs_check_lot_hold(done=True)
        lines._qs_hold_done_lots()
        return lines

    def write(self, vals):
        done_change = _DONE_QUANT_FIELDS.intersection(vals)
        if done_change:
            # A done line that took a held lot out: its quants stay as they are.
            self._qs_check_lot_hold(done=True)
        if _LOCATION_FIELDS.intersection(vals):
            self._qs_check_done_destination(vals)
        res = super().write(vals)
        if _GUARDED_FIELDS.intersection(vals):
            self._qs_check_lot_hold()
        if done_change:
            self._qs_check_lot_hold(done=True)
        if "lot_id" in vals:
            self._qs_hold_done_lots()
        return res

    def _action_done(self):
        self._qs_check_lot_hold()
        res = super()._action_done()
        # The move is marked done after its lines: state is not checked here.
        returns = self.exists().filtered(
            lambda line: line.lot_id
            and line.location_id.usage == "customer"
            and line.location_dest_id.usage == "internal"
        )
        returns.lot_id._qs_apply_decision(
            "block", _("Customer return."), own_companies=True
        )
        return res

    def _qs_hold_done_lots(self):
        """Put back to pending the lots of the done lines whose move's own
        operation type holds its lots. Only once the line is done: holding a lot
        deletes its lines not done, the line that moves it included. A line with
        no quantity moves nothing and holds nothing."""
        held = self.filtered(
            lambda line: line.state == "done"
            and line.lot_id
            and line.uom_id.compare(line.quantity, 0) > 0
            and line.move_id.picking_type_id.qs_hold_done_lots
        )
        lots_by_transfer = {}
        for line in held:
            lots = lots_by_transfer.get(line.reference, self.env["stock.lot"])
            lots_by_transfer[line.reference] = lots | line.lot_id
        for reference, lots in lots_by_transfer.items():
            lots._qs_apply_decision(
                "hold",
                _(
                    "Done in %(transfer)s, an operation type that holds its lots.",
                    transfer=reference,
                ),
                own_companies=True,
            )

    def _qs_hold_guarded(self, done=False):
        """Lines a pending or blocked lot may not be on: not done (or done, with
        `done`), leaving a location that does not bypass the reservation.

        Exempt, through markers on the cursor (never the context nor a field a
        caller could set): the moves of the dedicated operation, and the
        inventory moves of an inventory count Odoo is applying, toward an
        inventory location."""
        cache = self.env.cr.cache
        operation_move_ids = cache.get(OPERATION_KEY) or frozenset()
        applying_inventory = cache.get(INVENTORY_KEY)
        return self.filtered(
            lambda line: (
                line.state == "done" if done else line.state not in ("done", "cancel")
            )
            and line.lot_id
            and line.lot_id.qs_hold_state != "available"
            and not line.location_id.should_bypass_reservation()
            and line.move_id.id not in operation_move_ids
            and not (
                applying_inventory
                and line.is_inventory
                and line.location_dest_id.usage == "inventory"
            )
        )

    def _qs_check_lot_hold(self, done=False):
        guarded = self._qs_hold_guarded(done=done)
        if guarded:
            guarded[0]._qs_raise_lot_hold(guarded[0].location_id)

    def _qs_check_done_destination(self, vals):
        """Before a change of the locations of a done line (`vals` of the write):
        Odoo undoes the line at its old destination, then redoes it at the new
        one, with the new lot. Refused when its lot, old or new, is pending or
        blocked and a source or destination, old or new, does not bypass the
        reservation; the
        moves of the dedicated operation stay exempt."""
        new_lot = self._qs_browse_value("stock.lot", vals.get("lot_id"))
        new_destination = self._qs_browse_value(
            "stock.location", vals.get("location_dest_id")
        )
        new_source = self._qs_browse_value("stock.location", vals.get("location_id"))
        # Odoo takes the source and the lot of a quant written on the line from it.
        new_quant = self._qs_browse_value("stock.quant", vals.get("quant_id"))
        new_source |= new_quant.location_id
        new_lot |= new_quant.lot_id
        operation_move_ids = self.env.cr.cache.get(OPERATION_KEY) or frozenset()
        for line in self.filtered(
            lambda line: line.state == "done"
            and line.move_id.id not in operation_move_ids
        ):
            held = (line.lot_id | new_lot).filtered(
                lambda lot: lot.qs_hold_state != "available"
            )
            if not held:
                continue
            for location in (
                line.location_id | new_source | line.location_dest_id | new_destination
            ):
                if not location.should_bypass_reservation():
                    line._qs_raise_lot_hold(location, held[0])

    def _qs_browse_value(self, model, value):
        """The record of a many2one value given to write: an id, a record or
        nothing (an empty recordset)."""
        if isinstance(value, models.BaseModel):
            return value
        return self.env[model].browse(value or [])

    def _qs_raise_lot_hold(self, location, lot=None):
        raise UserError(
            _(
                "Lot %(lot)s is pending or blocked: it cannot be reserved nor "
                "moved from %(location)s. Use the dedicated operation of the lot.",
                lot=(lot or self.lot_id).display_name,
                location=location.display_name,
            )
        )
