# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from collections import defaultdict

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError
from odoo.tools.misc import clean_context, format_datetime

from odoo.addons.qs_lot_hold.models.stock_lot import cursor_marker

# Marker set on the cursor while a dossier is assembled: a dossier and its lines
# are created only then, never from a caller's values or context.
ASSEMBLY_KEY = "qs_lot_recall.assembly"
# Context keys of a caller that would narrow the dossier's stock quantity to one location
# or warehouse (stock product._get_domain_locations, Odoo 20.0).
CALLER_STOCK_KEYS = ("location", "search_location", "warehouse_id", "search_warehouse", "strict")


class QsLotRecallDossier(models.Model):
    _name = "qs.lot.recall.dossier"
    _description = "Lot Traceability Dossier"
    _order = "date desc, id desc"
    _check_company_auto = True

    # A lot with a done move is never deleted (stock.lot._unlink_except_qs_done_moves):
    # only the dossiers of a lot created by mistake follow its deletion (CM-15).
    lot_id = fields.Many2one(
        "stock.lot",
        string="Lot",
        required=True,
        readonly=True,
        index=True,
        ondelete="cascade",
        check_company=True,
    )
    product_id = fields.Many2one(related="lot_id.product_id")
    uom_id = fields.Many2one(related="lot_id.product_id.uom_id", string="Unit")
    date = fields.Datetime(required=True, readonly=True, default=fields.Datetime.now)
    user_id = fields.Many2one(
        "res.users",
        string="Author",
        required=True,
        readonly=True,
        default=lambda self: self.env.user,
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, readonly=True, index=True
    )
    line_ids = fields.One2many(
        "qs.lot.recall.dossier.line", "dossier_id", string="Lines", readonly=True
    )
    lot_line_ids = fields.One2many(
        "qs.lot.recall.dossier.line",
        "dossier_id",
        string="Transfers of the Lot",
        domain=[("direction", "=", "lot")],
        readonly=True,
    )
    upstream_line_ids = fields.One2many(
        "qs.lot.recall.dossier.line",
        "dossier_id",
        string="Consumed Lots",
        domain=[("direction", "=", "upstream")],
        readonly=True,
    )
    downstream_line_ids = fields.One2many(
        "qs.lot.recall.dossier.line",
        "dossier_id",
        string="Produced Lots",
        domain=[("direction", "=", "downstream")],
        readonly=True,
    )
    customer_line_ids = fields.One2many(
        "qs.lot.recall.dossier.line",
        "dossier_id",
        string="Customers",
        domain=[("direction", "=", "customer")],
        readonly=True,
    )
    line_count = fields.Integer(compute="_compute_line_count")
    # Recorded at assembly, never computed again.
    qty_received = fields.Float(
        string="Received or Produced",
        digits="Product Unit",
        readonly=True,
        help="Quantity of the lot received from suppliers or produced, up to the date "
        "of the dossier.",
    )
    qty_delivered = fields.Float(
        string="Delivered, Net of Returns",
        digits="Product Unit",
        readonly=True,
        help="Quantity of the lot delivered to customers less their returns: the sum of "
        "its customer lines.",
    )
    qty_in_stock = fields.Float(
        string="In Stock at the Dossier Date",
        digits="Product Unit",
        readonly=True,
        help="Quantity of the lot in the warehouses of the company at the date of the "
        "dossier.",
    )
    lot_ref = fields.Char(
        string="Lot Reference",
        readonly=True,
        help="Reference of the lot (the supplier's lot), as it was when the dossier was "
        "assembled.",
    )
    lot_properties = fields.Text(
        readonly=True,
        help="Properties of the lot (origin, production date...), as displayed when the "
        "dossier was assembled.",
    )

    @api.depends("line_ids")
    def _compute_line_count(self):
        for dossier in self:
            dossier.line_count = len(dossier.line_ids)

    @api.depends("lot_id", "date")
    @api.depends_context("tz")
    def _compute_display_name(self):
        for dossier in self:
            date = format_datetime(self.env, dossier.date, dt_format="short")
            dossier.display_name = f"{dossier.lot_id.display_name or ''} ({date})"

    # A dossier is a record of what was known at its date (evidence of a recall):
    # only the assembly creates it, and the access rights grant nobody a change.
    @api.model_create_multi
    def create(self, vals_list):
        self._qs_check_assembly()
        return super().create(vals_list)

    @api.model
    def _qs_check_assembly(self):
        if not (self.env.su or self.env.cr.cache.get(ASSEMBLY_KEY)):
            raise AccessError(
                self.env._(
                    "A traceability dossier is assembled from its lot, never written by hand."
                )
            )

    def action_open_lines(self):
        """The lines of the dossier in a list, to export them to a spreadsheet."""
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "qs_lot_recall.qs_lot_recall_dossier_line_action"
        )
        action["domain"] = [("dossier_id", "=", self.id)]
        return action

    def _qs_action_open(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Traceability Dossier"),
            "res_model": self._name,
            "res_id": self.id,
            "views": [(False, "form")],
        }

    # Assembly

    @api.model
    def _qs_assemble(self, lot):
        """Assemble and record the traceability dossier of `lot` now.

        Everything is read with the rights of the current user, limited to the company
        of the dossier (the lot's, or the current company for a lot shared by all
        companies): a record the user cannot read stays out, and a dossier never mixes
        two companies. Lines and figures take the done moves dated up to the date of
        the dossier only, and are recorded: they never change afterwards. Returns the
        dossier."""
        lot.ensure_one()
        company = lot.company_id or self.env.company
        # Nor the location or warehouse of the caller, which narrow the stock quantity to
        # it (stock/models/product.py:375, :378, :412).
        context = {
            key: value
            for key, value in clean_context(self.env.context).items()
            if key not in CALLER_STOCK_KEYS
        }
        dossiers = self.with_context(context, allowed_company_ids=company.ids)
        lot = lot.with_env(dossiers.env)
        date = fields.Datetime.now()
        produced, downstream_vals = dossiers._qs_downstream_line_vals(lot, date)
        customer_vals = dossiers._qs_customer_line_vals(lot | produced, date)
        vals_list = (
            dossiers._qs_lot_line_vals(lot, date)
            + dossiers._qs_upstream_line_vals(lot, date)
            + downstream_vals
            + customer_vals
        )
        lot_data = dossiers._qs_add_lot_data(vals_list, lot)
        delivered = sum(vals["quantity"] for vals in customer_vals if vals["lot_id"] == lot.id)
        with cursor_marker(dossiers.env, ASSEMBLY_KEY, True):
            dossier = dossiers.create(
                {
                    "lot_id": lot.id,
                    "date": date,
                    "user_id": dossiers.env.uid,
                    "company_id": company.id,
                    "qty_received": lot._qs_recall_received_quantity(date),
                    "qty_delivered": delivered,
                    "qty_in_stock": lot._qs_recall_stock_quantity(date),
                    **lot_data,
                    "line_ids": [Command.create(vals) for vals in vals_list],
                }
            )
        return dossier.with_env(self.env)

    @api.model
    def _qs_line_vals(self, direction, lot, quantity, **values):
        return {
            "direction": direction,
            "lot_id": lot.id,
            "product_id": lot.product_id.id,
            "quantity": quantity,
            **values,
        }

    @api.model
    def _qs_lot_line_vals(self, lot, cutoff):
        """The receipts, transfers and deliveries of the lot itself, one line per
        transfer, dated."""
        groups = self.env["stock.move.line"]._read_group(
            [
                ("lot_id", "=", lot.id),
                ("state", "=", "done"),
                ("picking_id", "!=", False),
                ("date", "<=", cutoff),
            ],
            ["picking_id"],
            ["quantity_product_uom:sum", "date:max"],
        )
        return [
            self._qs_picking_line_vals(lot, picking, quantity, date)
            for picking, quantity, date in groups
        ]

    @api.model
    def _qs_picking_line_vals(self, lot, picking, quantity, date):
        partner = picking.partner_id
        with_customer = "customer" in (picking.location_id.usage, picking.location_dest_id.usage)
        return self._qs_line_vals(
            "lot",
            lot,
            quantity,
            partner_id=partner.commercial_partner_id.id,
            partner_shipping_id=partner.id if with_customer else False,
            picking_id=picking.id,
            date=date,
        )

    @api.model
    def _qs_upstream_line_vals(self, lot, cutoff):
        """The lots consumed to produce the lot, step by step down to the materials.
        Each consumed lot has a line of its own, without transfer: the quantity
        consumed and the date of its first consumption; and one line per receipt of
        it from a supplier up to its last consumption: the supplier, the receipt, its date
        and the quantity received (ST-2.1.3.b); a later receipt went into nothing of the
        lot."""
        consumed_lines = lot._qs_recall_walk(upstream=True, date_to=cutoff)[1]
        materials = consumed_lines.lot_id
        quantities = defaultdict(float)
        dates = {}
        last_used = {}
        for line in consumed_lines.sorted("date"):
            quantities[line.lot_id] += line.quantity_product_uom
            dates.setdefault(line.lot_id, line.date)
            last_used[line.lot_id] = line.date
        receipts = self.env["stock.move.line"].search(
            [
                ("lot_id", "in", materials.ids),
                ("state", "=", "done"),
                ("location_id.usage", "=", "supplier"),
                ("date", "<=", cutoff),
            ],
            order="date, id",
        )
        received = {}
        for line in receipts:
            if line.date > last_used[line.lot_id]:
                continue
            entry = received.setdefault((line.lot_id, line.picking_id), [0.0, line.date, line])
            entry[0] += line.quantity_product_uom
        vals_list = [
            self._qs_line_vals(
                "upstream",
                material,
                quantity,
                partner_id=(
                    line.picking_id.partner_id or line.move_id.partner_id
                ).commercial_partner_id.id,
                picking_id=picking.id,
                date=date,
            )
            for (material, picking), (quantity, date, line) in received.items()
        ]
        vals_list += [
            self._qs_line_vals("upstream", material, quantities[material], date=dates[material])
            for material in materials
        ]
        return vals_list

    @api.model
    def _qs_downstream_line_vals(self, lot, cutoff):
        """The lots produced from the lot, step by step, with the quantity produced
        and the production date. Returns the produced lots and the line values."""
        produced_lines = lot._qs_recall_walk(date_to=cutoff)[1]
        quantities = defaultdict(float)
        dates = {}
        for line in produced_lines.sorted("date"):
            quantities[line.lot_id] += line.quantity_product_uom
            dates.setdefault(line.lot_id, line.date)
        produced = produced_lines.lot_id
        return produced, [
            self._qs_line_vals("downstream", item, quantities[item], date=dates[item])
            for item in produced
        ]

    @api.model
    def _qs_customer_line_vals(self, lots, cutoff):
        """For each lot and delivery address, the customer and the quantity delivered
        net of returns."""
        quantities = lots._qs_recall_customer_quantities(date_to=cutoff)
        return [
            self._qs_line_vals(
                "customer",
                lot,
                quantity,
                partner_id=address.commercial_partner_id.id,
                partner_shipping_id=address.id,
                date=date,
            )
            for (lot, address), (quantity, date) in quantities.items()
        ]

    @api.model
    def _qs_add_lot_data(self, vals_list, lot):
        """The supplier's data of each line's lot (ST-2.1.3.b): its reference and its
        properties as displayed, read once for all the lots. Returns those of `lot`,
        for the header of its dossier."""
        lot_ids = list(dict.fromkeys([lot.id, *(vals["lot_id"] for vals in vals_list)]))
        lots = self.env["stock.lot"].browse(lot_ids)
        refs = {item.id: item.ref for item in lots}
        properties = lots._qs_recall_properties_text()
        for vals in vals_list:
            vals["lot_ref"] = refs.get(vals["lot_id"]) or False
            vals["lot_properties"] = properties.get(vals["lot_id"]) or False
        return {
            "lot_ref": refs.get(lot.id) or False,
            "lot_properties": properties.get(lot.id) or False,
        }
