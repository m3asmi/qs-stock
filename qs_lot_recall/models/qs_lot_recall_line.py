# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .qs_lot_recall import RECALL_WRITE, RECALL_WRITE_KEY
from .qs_lot_recall_record import _check_before_create


class QsLotRecallLine(models.Model):
    """A lot of a recall and its reconciliation. Created by the opening and written by the
    closing only (sudo): no group has the right to create or change one."""

    _name = "qs.lot.recall.line"
    _description = "Lot Recall Line"
    _order = "recall_id, id"

    # The closing reads the lines of the opening: whoever asks, the superuser included, a
    # line is created by the opening only, never removed, and written by the closing only,
    # which records the figures it closes on and nothing else.
    _qs_closing_fields = frozenset(
        {"closed_qty_returned", "closed_qty_destroyed", "closed_qty_unrecovered"}
    )

    # One open recall per lot and company: a return is counted by one recall only. Held by
    # the database, whatever two openings racing on the same lot read.
    _one_open_recall_per_lot = models.UniqueIndex(
        "(lot_id, company_id) WHERE state = 'open'",
        "A lot is in one open recall of its company at a time.",
    )

    recall_id = fields.Many2one(
        "qs.lot.recall",
        string="Recall",
        required=True,
        readonly=True,
        index=True,
        ondelete="cascade",
    )
    company_id = fields.Many2one(related="recall_id.company_id", store=True, index=True)
    state = fields.Selection(related="recall_id.state", store=True)
    lot_id = fields.Many2one(
        "stock.lot", string="Lot", required=True, readonly=True, index=True, ondelete="restrict"
    )
    product_id = fields.Many2one(related="lot_id.product_id")
    uom_id = fields.Many2one(related="lot_id.product_id.uom_id", string="Unit")
    dossier_id = fields.Many2one(
        "qs.lot.recall.dossier",
        string="Dossier at the Opening",
        required=True,
        readonly=True,
        ondelete="restrict",
    )
    # The date and the figures of the dossier, recorded by the opening: the line reads its
    # own, whatever happens to the dossier.
    dossier_date = fields.Datetime(
        string="Dossier Date",
        required=True,
        readonly=True,
        help="Returns are counted from this date: the dossier nets those before it.",
    )
    qty_initial = fields.Float(
        string="Initial Quantity",
        digits="Product Unit",
        readonly=True,
        help="Received or produced, at the opening.",
    )
    qty_distributed = fields.Float(
        string="Distributed",
        digits="Product Unit",
        readonly=True,
        help="Delivered to customers net of their returns, at the opening.",
    )
    qty_in_stock = fields.Float(
        string="In Stock at the Opening",
        digits="Product Unit",
        readonly=True,
        help="Quantity of the lot in the warehouses of the company at the date of the "
        "dossier.",
    )
    qty_returned = fields.Float(
        string="Returned",
        digits="Product Unit",
        compute="_compute_figures",
        help="Received back from customers into the warehouses after the opening.",
    )
    qty_destroyed = fields.Float(
        string="Destroyed",
        digits="Product Unit",
        compute="_compute_figures",
        help="Destroyed at customers, with an attestation.",
    )
    qty_unrecovered = fields.Float(
        string="Unrecovered",
        digits="Product Unit",
        compute="_compute_figures",
        help="Not recovered, with a justification.",
    )
    qty_gap = fields.Float(
        string="Left to Account For",
        digits="Product Unit",
        compute="_compute_figures",
        help="Distributed, less returned, destroyed and unrecovered: zero to close.",
    )
    # The figures the recall was closed on: a closed recall reads them, whatever moves later.
    closed_qty_returned = fields.Float(
        string="Returned at the Closing", digits="Product Unit", readonly=True
    )
    closed_qty_destroyed = fields.Float(
        string="Destroyed at the Closing", digits="Product Unit", readonly=True
    )
    closed_qty_unrecovered = fields.Float(
        string="Unrecovered at the Closing", digits="Product Unit", readonly=True
    )

    @api.depends("lot_id")
    def _compute_display_name(self):
        for line in self:
            line.display_name = line.lot_id.display_name

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(RECALL_WRITE_KEY) is not RECALL_WRITE:
            raise AccessError(self.env._("The lots of a recall are those of its opening."))
        # Whoever holds the marker, the creation right is checked first, then the recall is
        # checked open and locked before the INSERT.
        _check_before_create(self, vals_list)
        return super().create(vals_list)

    def write(self, vals):
        # Nobody has the right: a user is refused for it first, the superuser below.
        self.check_access("write")
        if self.env.context.get(
            RECALL_WRITE_KEY
        ) is not RECALL_WRITE or not self._qs_closing_fields.issuperset(vals):
            raise UserError(
                self.env._(
                    "The lots of a recall and their figures are those of its opening and its "
                    "closing."
                )
            )
        # Whoever holds the marker, the recall is checked open and locked before the write:
        # the closing writes its lines before its state.
        self.recall_id._qs_touch_open()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_opening(self):
        raise UserError(self.env._("A lot of a recall is never removed from it."))

    @api.depends(
        "state",
        "qty_distributed",
        "closed_qty_returned",
        "closed_qty_destroyed",
        "closed_qty_unrecovered",
        "recall_id.destruction_ids",
        "recall_id.unrecovered_ids.quantity",
        "recall_id.unrecovered_ids.lot_id",
    )
    def _compute_figures(self):
        live = self.filtered(lambda line: line.state == "open")._qs_live_figures()
        for line in self:
            if line in live:
                returned, destroyed, unrecovered = live[line]
            else:
                returned = line.closed_qty_returned
                destroyed = line.closed_qty_destroyed
                unrecovered = line.closed_qty_unrecovered
            line.qty_returned = returned
            line.qty_destroyed = destroyed
            line.qty_unrecovered = unrecovered
            line.qty_gap = line.qty_distributed - returned - destroyed - unrecovered

    def _qs_customers(self):
        """The customers the lots were delivered to, as the dossiers of the opening show
        them (commercial partners)."""
        lines = self.dossier_id.customer_line_ids.filtered(
            lambda dossier_line: dossier_line.lot_id in self.lot_id
        )
        return lines.partner_id

    def _qs_live_figures(self):
        """{line: (returned, destroyed, unrecovered)}, read now from the done moves and
        the records of the recall's company. sudo with the company in the domain: every
        reader, the storekeeper as the executive who closes, gets the same figures."""
        MoveLine = self.env["stock.move.line"].sudo()
        Unrecovered = self.env["qs.lot.recall.unrecovered"].sudo()
        figures = {}
        for line in self.sudo():
            lot_done = [("lot_id", "=", line.lot_id.id), ("state", "=", "done")]
            returned = MoveLine._read_group(
                [
                    *lot_done,
                    ("company_id", "=", line.company_id.id),
                    ("location_id.usage", "=", "customer"),
                    ("location_dest_id.usage", "=", "internal"),
                    # The dossier nets what was returned up to its date.
                    ("date", ">", line.dossier_date),
                ],
                [],
                ["quantity_product_uom:sum"],
            )[0][0]
            destroyed = MoveLine._read_group(
                [
                    *lot_done,
                    ("company_id", "=", line.company_id.id),
                    ("move_id", "in", line.recall_id.destruction_ids.move_id.ids),
                ],
                [],
                ["quantity_product_uom:sum"],
            )[0][0]
            unrecovered = Unrecovered._read_group(
                [("recall_id", "=", line.recall_id.id), ("lot_id", "=", line.lot_id.id)],
                [],
                ["quantity:sum"],
            )[0][0]
            figures[line.with_env(self.env)] = (
                returned or 0.0,
                destroyed or 0.0,
                unrecovered or 0.0,
            )
        return figures
