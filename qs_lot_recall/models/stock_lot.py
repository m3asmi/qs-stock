# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from collections import defaultdict

from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.tools.mail import html2plaintext


class StockLot(models.Model):
    _inherit = "stock.lot"

    qs_recall_dossier_count = fields.Integer(
        string="Dossiers",
        compute="_compute_qs_recall_dossier_count",
        groups="stock.group_stock_user",
    )
    # Read through the context key qs_lot_recall_picking_id (the lots of a transfer).
    qs_recall_picking_qty = fields.Float(
        string="Quantity in the Transfer",
        digits="Product Unit",
        compute="_compute_qs_recall_picking_qty",
        groups="stock.group_stock_user",
    )

    @api.depends_context("uid", "allowed_company_ids")
    def _compute_qs_recall_dossier_count(self):
        counts = dict(
            self.env["qs.lot.recall.dossier"]._read_group(
                [("lot_id", "in", self._origin.ids)], ["lot_id"], ["__count"]
            )
        )
        for lot in self:
            lot.qs_recall_dossier_count = counts.get(lot._origin, 0)

    @api.depends_context("qs_lot_recall_picking_id")
    def _compute_qs_recall_picking_qty(self):
        picking_id = self.env.context.get("qs_lot_recall_picking_id")
        quantities = {}
        if isinstance(picking_id, int):
            quantities = dict(
                self.env["stock.move.line"]._read_group(
                    [
                        ("lot_id", "in", self._origin.ids),
                        ("picking_id", "=", picking_id),
                        ("state", "=", "done"),
                    ],
                    ["lot_id"],
                    ["quantity_product_uom:sum"],
                )
            )
        for lot in self:
            lot.qs_recall_picking_qty = quantities.get(lot._origin, 0.0)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_qs_done_moves(self):
        """A lot carrying a done move line is never deleted, whoever asks, the
        superuser included (CM-15): its done lines would lose their lot, and the
        traceability with them. Odoo only refuses while a quant holds the lot."""
        # sudo: a done line the user cannot read (another company) protects the lot too.
        line = (
            self.env["stock.move.line"]
            .sudo()
            .search([("lot_id", "in", self.ids), ("state", "=", "done")], limit=1)
        )
        if line:
            raise UserError(
                self.env._(
                    "Lot %(lot)s carries done stock moves: it cannot be deleted, its "
                    "traceability would be lost.",
                    lot=line.lot_id.display_name,
                )
            )

    def action_qs_lot_recall_dossier(self):
        """Assemble the traceability dossier of the lot now and open it."""
        self.ensure_one()
        return self.env["qs.lot.recall.dossier"]._qs_assemble(self)._qs_action_open()

    def action_qs_lot_recall_alert(self):
        """A new alert on the lot, in its company, the lot being its source (CM-13)."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Alert"),
            "res_model": "qs.lot.recall.alert",
            "views": [(False, "form")],
            "context": {
                "default_lot_ids": [Command.set(self.ids)],
                "default_source_type": "lot",
                "default_company_id": (self.company_id or self.env.company).id,
            },
        }

    def action_qs_lot_recall_dossiers(self):
        """The dossiers already assembled for the lot."""
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "qs_lot_recall.qs_lot_recall_dossier_action"
        )
        action["domain"] = [("lot_id", "=", self.id)]
        return action

    def _qs_recall_walk(self, upstream=False, starts=None, date_to=False):
        """Follow the consumed-produced links of the done move lines of these lots
        (stock fields, filled by mrp), level by level: two searches per level, whatever
        the number of lots. Without `starts`, each lot is followed once, so that a cycle
        in the links ends the walk.

        Downstream (default): returns the lines where the lots were consumed and the
        lines produced from them, down to the last produced lot. Upstream: the lines
        that produced the lots and the lines they consumed, up to the materials.
        `starts` ({lot id: datetime}, one for each lot of self): each lot is followed
        only through its lines done from its start, a lot met on the way from the date
        of the earliest line that brought it: a lot met again through an earlier line
        is followed again from it. Starts only decrease, over a finite set of lines, so
        a cycle still ends the walk. `date_to`: only the lines done up to that date.
        Only the lines of the companies of the context (`env.companies`), by an explicit
        domain: in sudo or as the superuser too, which no company rule restricts."""
        MoveLine = self.env["stock.move.line"]
        link, back = ("consume_line_ids", "produce_line_ids")
        if not upstream:
            link, back = back, link
        starts = dict(starts) if starts is not None else None
        bounds = [("company_id", "in", self.env.companies.ids)]
        if date_to:
            bounds.append(("date", "<=", date_to))
        seen = set(self.ids)
        frontier = self
        sources = linked = MoveLine
        while frontier:
            domain = [
                ("lot_id", "in", frontier.ids),
                ("state", "=", "done"),
                (link, "!=", False),
                *bounds,
            ]
            if starts is not None:
                domain.append(("date", ">=", min(starts[lot_id] for lot_id in frontier.ids)))
            lines = MoveLine.search(domain) - sources
            if starts is not None:
                lines = lines.filtered(lambda line: line.date >= starts[line.lot_id.id])
            if not lines:
                break
            found = (
                MoveLine.search(
                    [
                        (back, "in", lines.ids),
                        ("state", "=", "done"),
                        ("lot_id", "!=", False),
                        *bounds,
                    ]
                )
                - linked
            )
            sources |= lines
            linked |= found
            if starts is None:
                frontier = found.lot_id.filtered(lambda lot: lot.id not in seen)
                seen.update(frontier.ids)
                continue
            # A lot met again through an earlier line is walked again from that line:
            # what was made from it in between holds the material too.
            lowered = set()
            for line in found:
                if line.lot_id.id not in starts or line.date < starts[line.lot_id.id]:
                    starts[line.lot_id.id] = line.date
                    lowered.add(line.lot_id.id)
            frontier = found.lot_id.filtered(lambda lot: lot.id in lowered)
        return sources, linked

    def _qs_recall_customer_quantities(self, starts=None, date_to=False):
        """Net quantity of these lots delivered to each delivery address (the partner of
        the delivery): deliveries to a customer location less returns from one, with
        the date of the last delivery. A return nets against the delivery it returns
        (origin_returned_move_id); only without that link, against the partner of its
        transfer or, failing that, the first address of the same commercial partner
        that received the lot. Only the addresses that received a delivery are kept.
        `starts` ({lot id: datetime}): only the lines done from the start of their lot;
        `date_to`: only those done up to that date.
        Returns {(lot, address): [quantity, date]}."""
        domain = [
            ("lot_id", "in", self.ids),
            ("state", "=", "done"),
            "|",
            ("location_id.usage", "=", "customer"),
            ("location_dest_id.usage", "=", "customer"),
        ]
        if starts:
            domain.append(("date", ">=", min(starts.values())))
        if date_to:
            domain.append(("date", "<=", date_to))
        lines = self.env["stock.move.line"].search(domain, order="date, id")
        if starts:
            lines = lines.filtered(lambda line: line.date >= starts[line.lot_id.id])
        result = {}
        by_customer = defaultdict(list)
        for line in lines:
            if line.location_id.usage == "customer" or line.location_dest_id.usage != "customer":
                continue
            address = line.picking_id.partner_id or line.move_id.partner_id
            key = (line.lot_id, address)
            if key not in result:
                result[key] = [0.0, line.date]
                by_customer[line.lot_id, address.commercial_partner_id].append(key)
            result[key][0] += line.quantity_product_uom
            result[key][1] = max(result[key][1], line.date)
        # (move, lot) of each delivery kept: a move may carry several lots, each kept
        # from its own start.
        delivered = {(line.move_id, line.lot_id) for line in lines}
        for line in lines:
            if line.location_id.usage != "customer" or line.location_dest_id.usage == "customer":
                continue
            # The return of a delivery left out (before the start of its lot) nets nothing:
            # that delivery is not counted either.
            origin = line.move_id.origin_returned_move_id
            if origin and (origin, line.lot_id) not in delivered:
                continue
            key = self._qs_recall_returned_key(line, result, by_customer)
            if key:
                result[key][0] -= line.quantity_product_uom
        return result

    @api.model
    def _qs_recall_returned_key(self, line, result, by_customer):
        """The (lot, address) of `result` a return line nets against, or False."""
        origin = line.move_id.origin_returned_move_id
        if origin:
            key = (line.lot_id, origin.picking_id.partner_id or origin.partner_id)
            return key if key in result else False
        partner = line.picking_id.partner_id or line.move_id.partner_id
        if (line.lot_id, partner) in result:
            return line.lot_id, partner
        keys = by_customer.get((line.lot_id, partner.commercial_partner_id))
        return keys[0] if keys else False

    def _qs_recall_stock_quantity(self, date):
        """Quantity of the lot in the warehouses of the current companies at `date`: what
        the quants hold now, less what entered them after `date`, plus what left them
        after it, as stock.lot._product_qty computes a past date (whatever the clock)."""
        self.ensure_one()
        # (quants, -, -, moves in, moves out), the order stock.lot._product_qty unpacks.
        locations = self.env["product.product"]._get_domain_locations()
        lot = Domain("lot_id", "=", self.id)
        later = lot & Domain([("state", "=", "done"), ("date", ">", date)])
        MoveLine = self.env["stock.move.line"]
        on_hand = self.env["stock.quant"]._read_group(
            lot & locations[0], [], ["quantity:sum"]
        )[0][0]
        entered = MoveLine._read_group(
            later & locations[3], [], ["quantity_product_uom:sum"]
        )[0][0]
        left = MoveLine._read_group(later & locations[4], [], ["quantity_product_uom:sum"])[0][0]
        return (on_hand or 0.0) - (entered or 0.0) + (left or 0.0)

    def _qs_recall_received_quantity(self, date):
        """Quantity of the lot received from a supplier or produced, up to `date`."""
        self.ensure_one()
        groups = self.env["stock.move.line"]._read_group(
            [
                ("lot_id", "=", self.id),
                ("state", "=", "done"),
                ("date", "<=", date),
                ("location_id.usage", "in", ("supplier", "production")),
                ("location_dest_id.usage", "not in", ("supplier", "production")),
            ],
            [],
            ["quantity_product_uom:sum"],
        )
        return groups[0][0] or 0.0

    def _qs_recall_properties_text(self):
        """The properties of each lot as displayed, "Label: value; ...", by lot id."""
        texts = {}
        for values in self.read(["lot_properties"]):
            parts = []
            for prop in values["lot_properties"] or []:
                text = self._qs_recall_property_text(prop)
                if text:
                    parts.append(f"{prop.get('string') or prop.get('name')}: {text}")
            texts[values["id"]] = "; ".join(parts)
        return texts

    @api.model
    def _qs_recall_property_text(self, prop):
        kind = prop.get("type")
        value = prop.get("value")
        if kind == "boolean":
            if "value" not in prop:
                return False
            return self.env._("Yes") if value else self.env._("No")
        # Not `value in (...)`: 0 == False, and a number 0 is a value.
        if value is None or value is False or value in ("", []):
            return False
        if kind == "many2one":
            return value[1] if isinstance(value, (list, tuple)) else False
        if kind == "many2many":
            names = [pair[1] for pair in value if isinstance(pair, (list, tuple))]
            return ", ".join(name for name in names if name)
        if kind == "selection":
            return dict(prop.get("selection") or []).get(value, value)
        if kind == "tags":
            labels = {tag[0]: tag[1] for tag in prop.get("tags") or []}
            return ", ".join(labels.get(tag, tag) for tag in value)
        if kind == "html":
            return html2plaintext(value)
        return str(value)
