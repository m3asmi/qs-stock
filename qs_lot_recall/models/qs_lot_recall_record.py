# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .qs_lot_recall import RECALL_WRITE, RECALL_WRITE_KEY

COST_TYPES = [
    ("transport", "Transport"),
    ("storage", "Storage"),
    ("analysis", "Analyses"),
    ("destruction", "Destruction"),
    ("other", "Other"),
]


def _check_same_recall(records, vals):
    """A record of a recall never moves to another one: it would escape the rules of its
    recall (the ir.access restriction "recall open" is checked before a write only)."""
    if "recall_id" in vals and any(record.recall_id.id != vals["recall_id"] for record in records):
        raise UserError(records.env._("A record of a recall never changes recall."))


def _touch_before_create(model, vals_list):
    """The recalls `vals_list` creates records of, read before the INSERT, so that a
    refusal leaves nothing behind, even for a caller that catches it without a savepoint:
    the user must read them (their company), then they must be open and their rows are
    updated (`qs.lot.recall._qs_touch_open`). The right is refused before the state, and
    a recall the user may not read is never touched."""
    default = model.default_get(["recall_id"]).get("recall_id")
    recalls = model.env["qs.lot.recall"].browse(
        {vals.get("recall_id", default) for vals in vals_list} - {False, None}
    )
    recalls.check_access("read")
    recalls._qs_touch_open()


def _check_before_create(model, vals_list):
    """Every creation of a record of a recall (a line, a destruction, an unrecovered
    quantity, a cost), the superuser's included, needs its recall open and is serialized
    with the closing: after the access rights, which refuse a user first, and before the
    INSERT."""
    model.check_access("create")
    _touch_before_create(model, vals_list)


def _check_before_write(records, vals):
    """Every change of an unrecovered quantity or a cost, the superuser's included, needs
    its recall open and is serialized with the closing (`qs.lot.recall._qs_touch_open`):
    after the access rights, which refuse a user first, and before the change."""
    records.check_access("write")
    _check_same_recall(records, vals)
    records.recall_id._qs_touch_open()


class QsLotRecallDestruction(models.Model):
    """A destruction at a customer, with its attestation: the evidence of the destroyed
    quantity, whose figure is read from its scrap move. Created by the wizard Record a
    Destruction only, after its checks, and never changed nor deleted: nobody, the
    superuser included, creates one otherwise."""

    _name = "qs.lot.recall.destruction"
    _description = "Lot Recall Destruction"
    _order = "date desc, id desc"

    recall_id = fields.Many2one(
        "qs.lot.recall",
        string="Recall",
        required=True,
        readonly=True,
        index=True,
        ondelete="cascade",
    )
    lot_id = fields.Many2one(
        "stock.lot", string="Lot", required=True, readonly=True, ondelete="restrict"
    )
    partner_id = fields.Many2one(
        "res.partner", string="Customer", required=True, readonly=True, ondelete="restrict"
    )
    move_id = fields.Many2one(
        "stock.move", string="Scrap Move", required=True, readonly=True, ondelete="restrict"
    )
    quantity = fields.Float(digits="Product Unit", compute="_compute_quantity")
    uom_id = fields.Many2one(related="lot_id.product_id.uom_id", string="Unit")
    date = fields.Datetime(required=True, readonly=True)
    user_id = fields.Many2one(
        "res.users", string="Recorded By", required=True, readonly=True, ondelete="restrict"
    )
    # In the destruction's own row, not an attachment: only its write, which refuses
    # everybody, could change it.
    attestation = fields.Binary(
        string="Destruction Attestation", required=True, readonly=True, attachment=False
    )
    attestation_name = fields.Char(string="Attestation File Name", readonly=True)

    @api.depends("move_id", "lot_id")
    def _compute_quantity(self):
        # sudo: the quantity of the evidence, whatever moves the reader may read.
        groups = self.env["stock.move.line"].sudo()._read_group(
            [("move_id", "in", self.move_id.ids), ("state", "=", "done")],
            ["move_id", "lot_id"],
            ["quantity_product_uom:sum"],
        )
        quantities = {(move.id, lot.id): quantity for move, lot, quantity in groups}
        for destruction in self:
            destruction.quantity = quantities.get(
                (destruction.move_id.id, destruction.lot_id.id), 0.0
            )

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get(RECALL_WRITE_KEY) is not RECALL_WRITE:
            raise AccessError(
                self.env._("A destruction is recorded with Record a Destruction only.")
            )
        _check_before_create(self, vals_list)
        return super().create(vals_list)

    # No super(): a destruction is a trace, whoever asks.
    def write(self, vals):  # pylint: disable=method-required-super
        self.check_access("write")
        raise UserError(self.env._("A destruction is never changed."))

    @api.ondelete(at_uninstall=False)
    def _unlink_except_evidence(self):
        raise UserError(self.env._("A destruction is never deleted."))


class QsLotRecallUnrecovered(models.Model):
    """A quantity of a recalled lot not recovered, with its justification (consumed,
    lost...): it counts in the reconciliation of the recall."""

    _name = "qs.lot.recall.unrecovered"
    _description = "Lot Recall Unrecovered Quantity"
    _order = "recall_id, id"

    recall_id = fields.Many2one(
        "qs.lot.recall",
        string="Recall",
        required=True,
        index=True,
        ondelete="cascade",
    )
    # Restricted: deleting the customer or the lot never changes the record of a closed recall.
    lot_id = fields.Many2one("stock.lot", string="Lot", required=True, ondelete="restrict")
    partner_id = fields.Many2one("res.partner", string="Customer", ondelete="restrict")
    quantity = fields.Float(digits="Product Unit", required=True)
    uom_id = fields.Many2one(related="lot_id.product_id.uom_id", string="Unit")
    justification = fields.Text(required=True)

    @api.constrains("recall_id", "lot_id", "quantity", "justification")
    def _check_unrecovered(self):
        for record in self:
            if record.lot_id not in record.recall_id.line_ids.lot_id:
                raise ValidationError(
                    self.env._(
                        "Lot %(lot)s is not a lot of recall %(recall)s.",
                        lot=record.lot_id.display_name,
                        recall=record.recall_id.name,
                    )
                )
            if record.uom_id.compare(record.quantity, 0.0) <= 0:
                raise ValidationError(self.env._("An unrecovered quantity is above zero."))
            if not (record.justification or "").strip():
                raise ValidationError(
                    self.env._("An unrecovered quantity needs its justification.")
                )

    @api.model_create_multi
    def create(self, vals_list):
        _check_before_create(self, vals_list)
        return super().create(vals_list)

    def write(self, vals):
        _check_before_write(self, vals)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_if_recall_open(self):
        self.recall_id._qs_touch_open()


class QsLotRecallCost(models.Model):
    """A cost of a recall (CM-13): read by the recall groups only."""

    _name = "qs.lot.recall.cost"
    _description = "Lot Recall Cost"
    _order = "date desc, id desc"

    recall_id = fields.Many2one(
        "qs.lot.recall",
        string="Recall",
        required=True,
        index=True,
        ondelete="cascade",
    )
    cost_type = fields.Selection(COST_TYPES, string="Type", required=True)
    date = fields.Date(required=True, default=fields.Date.context_today)
    description = fields.Char()
    currency_id = fields.Many2one(related="recall_id.currency_id")
    amount = fields.Monetary(required=True)

    @api.model_create_multi
    def create(self, vals_list):
        _check_before_create(self, vals_list)
        return super().create(vals_list)

    def write(self, vals):
        _check_before_write(self, vals)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_if_recall_open(self):
        self.recall_id._qs_touch_open()
