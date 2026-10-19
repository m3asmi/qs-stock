# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import format_datetime


class StockLocation(models.Model):
    _inherit = "stock.location"

    def _qs_recall_exposure(self, date_from, date_to):
        """The lots exposed in this location over a period (CM-14), and what became of
        them: present in the location or one of its children at some time between
        `date_from` and `date_to`; then, each from its own first presence in the
        location within the period (the start of the period for a lot already there,
        its entry otherwise), moved to another internal location, consumed, produced
        from an exposed lot (step by step, from its production) or delivered (net of
        returns, per delivery address).

        Read with the rights of the current user, limited to the company of the
        location. Returns the exposed lots and the values of the result lines (kind,
        lot, location, partner, quantity, date)."""
        self.ensure_one()
        date_from = fields.Datetime.to_datetime(date_from)
        date_to = fields.Datetime.to_datetime(date_to)
        if not (date_from and date_to) or date_from > date_to:
            raise UserError(self.env._("The exposure period needs a start before its end."))
        location = self.with_context(
            allowed_company_ids=(self.company_id or self.env.company).ids
        )
        present, vals_list, starts = location._qs_recall_present_lots(date_from, date_to)
        MoveLine = location.env["stock.move.line"]
        moved = MoveLine.search(
            [
                ("lot_id", "in", present.ids),
                ("state", "=", "done"),
                ("date", ">=", date_from),
                ("location_id", "child_of", location.id),
                ("location_dest_id.usage", "=", "internal"),
            ],
            order="date, id",
        ).filtered(
            lambda line: line.date >= starts[line.lot_id.id]
            and not location._qs_recall_contains(line.location_dest_id)
        )
        consumed_lines, produced_lines = present._qs_recall_walk(starts=starts)
        produced = produced_lines.lot_id
        # A lot made from exposed material counts from its earliest such production,
        # even when it was present in the location only later.
        for line in produced_lines:
            if line.lot_id.id not in starts or line.date < starts[line.lot_id.id]:
                starts[line.lot_id.id] = line.date
        vals_list += [
            self._qs_recall_exposure_vals("moved", line, line.location_dest_id)
            for line in moved
        ]
        vals_list += [
            self._qs_recall_exposure_vals("consumed", line, line.location_id)
            for line in consumed_lines
        ]
        vals_list += [
            self._qs_recall_exposure_vals("produced", line, line.location_dest_id)
            for line in produced_lines
        ]
        deliveries = (present | produced)._qs_recall_customer_quantities(starts=starts)
        vals_list += [
            {
                "kind": "delivered",
                "lot_id": lot.id,
                "partner_id": address.commercial_partner_id.id,
                "quantity": quantity,
                "date": date,
            }
            for (lot, address), (quantity, date) in deliveries.items()
        ]
        return (present | produced).with_env(self.env), vals_list

    def _qs_hold_exposed_lots(self, date_from, date_to, reason):
        """Put on hold at once, wherever they are, the lots exposed in this location
        over the period (CM-14), through the decisions of qs_lot_hold: a traced
        decision with its reason for each lot still available; a lot already pending
        or blocked keeps its state. The one method for the exposed lots screen and for
        a business module (a cold chain reading out of range, for instance); it needs
        the hold group of qs_lot_hold. Returns the exposed lots."""
        self.ensure_one()
        lots = self._qs_recall_exposure(date_from, date_to)[0]
        if (reason or "").strip():
            reason = self.env._(
                "%(reason)s (exposed in %(location)s from %(start)s to %(end)s)",
                reason=reason.strip(),
                location=self.display_name,
                start=format_datetime(self.env, date_from, dt_format="short"),
                end=format_datetime(self.env, date_to, dt_format="short"),
            )
        # A lot shared by all companies is decided in the location's company, as the
        # exposure was read there, not in the company the user happens to be active in.
        lots.with_company(self.company_id or self.env.company).filtered(
            lambda lot: lot.qs_hold_state == "available"
        )._qs_decide("hold", reason)
        return lots

    def _qs_recall_present_lots(self, date_from, date_to):
        """Lots in the location at the start of the period (what entered it less what
        left it before) or moved into, out of or within it during the period. Returns
        them with the values of their result lines (the quantity there at the start
        plus the quantity that entered during the period) and their first presence in
        the location within the period, {lot id: datetime}."""
        MoveLine = self.env["stock.move.line"]
        done = [("state", "=", "done"), ("lot_id", "!=", False)]
        inside = ("location_dest_id", "child_of", self.id)
        leaving = ("location_id", "child_of", self.id)
        before = [*done, ("date", "<", date_from)]
        entered = dict(
            MoveLine._read_group([*before, inside], ["lot_id"], ["quantity_product_uom:sum"])
        )
        left = dict(
            MoveLine._read_group([*before, leaving], ["lot_id"], ["quantity_product_uom:sum"])
        )
        quantities = {}
        dates = {}
        for lot, quantity in entered.items():
            quantity -= left.get(lot, 0.0)
            if lot.uom_id.compare(quantity, 0) > 0:
                quantities[lot] = quantity
                dates[lot] = date_from
        during = MoveLine.search(
            [
                *done,
                ("date", ">=", date_from),
                ("date", "<=", date_to),
                "|",
                inside,
                leaving,
            ],
            order="date, id",
        )
        for line in during:
            quantities.setdefault(line.lot_id, 0.0)
            dates.setdefault(line.lot_id, line.date)
            if self._qs_recall_contains(line.location_dest_id) and not self._qs_recall_contains(
                line.location_id
            ):
                quantities[line.lot_id] += line.quantity_product_uom
        present = MoveLine.env["stock.lot"].browse([lot.id for lot in quantities])
        vals_list = [
            {
                "kind": "present",
                "lot_id": lot.id,
                "location_id": self.id,
                "quantity": quantities[lot],
                "date": dates[lot],
            }
            for lot in present
        ]
        return present, vals_list, {lot.id: dates[lot] for lot in present}

    def _qs_recall_contains(self, location):
        """Whether `location` is this location or one of its children."""
        return bool(location.parent_path) and location.parent_path.startswith(self.parent_path)

    def _qs_recall_exposure_vals(self, kind, line, location):
        return {
            "kind": kind,
            "lot_id": line.lot_id.id,
            "location_id": location.id,
            "quantity": line.quantity_product_uom,
            "date": line.date,
        }
