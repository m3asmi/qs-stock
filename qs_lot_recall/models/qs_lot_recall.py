# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL
from odoo.tools.misc import clean_context, formatLang

from .res_company import NOTIFICATION_GROUP

MANAGER_GROUP = "qs_lot_recall.group_lot_recall_manager"
EXECUTIVE_GROUP = "qs_lot_recall.group_lot_recall_direction"
# Private marker: a Python object put in the context by this module only. A client's
# context comes from JSON and can never hold it.
RECALL_WRITE_KEY = "qs_lot_recall_write"
RECALL_WRITE = object()

RECALL_STATES = [("open", "Open"), ("closed", "Closed")]


class QsLotRecall(models.Model):
    """The recall of lots, opened from an alert (CM-13, MA-3). Its lots and their dossiers
    are those of its opening; it closes when each lot's distributed quantity is returned,
    destroyed at a customer or justified as not recovered."""

    _name = "qs.lot.recall"
    _description = "Lot Recall"
    _inherit = ["mail.thread"]
    _order = "date_open desc, id desc"
    _check_company_auto = True

    # The values a client gives to open a recall: the opening sets all the others. A module
    # that adds a value typed at the opening extends it.
    _qs_open_fields = frozenset({"alert_id"})
    # Written by the opening and the closing only: the superuser and the Close button write
    # the state, which the closing checks; nobody, the superuser included, writes the others.
    _qs_server_fields = frozenset(
        {
            "name",
            "company_id",
            "alert_id",
            "state",
            "date_open",
            "user_id",
            "date_closed",
            "closed_by_id",
            "line_ids",
            "destruction_ids",
        }
    )

    name = fields.Char(string="Reference", required=True, readonly=True, copy=False, default="/")
    # Every link a closed recall freezes is restricted: deleting its target never changes it.
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        readonly=True,
        index=True,
        ondelete="restrict",
    )
    alert_id = fields.Many2one(
        "qs.lot.recall.alert",
        string="Alert",
        required=True,
        readonly=True,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    state = fields.Selection(
        RECALL_STATES, required=True, readonly=True, default="open", copy=False, tracking=True
    )
    date_open = fields.Datetime(string="Opened On", required=True, readonly=True, copy=False)
    user_id = fields.Many2one(
        "res.users", string="Opened By", required=True, readonly=True, ondelete="restrict"
    )
    date_closed = fields.Datetime(string="Closed On", readonly=True, copy=False)
    closed_by_id = fields.Many2one(
        "res.users", string="Closed By", readonly=True, copy=False, ondelete="restrict"
    )
    line_ids = fields.One2many("qs.lot.recall.line", "recall_id", string="Lots", readonly=True)
    lot_ids = fields.Many2many(
        "stock.lot", string="Recalled Lots", compute="_compute_lot_ids", search="_search_lot_ids"
    )
    destruction_ids = fields.One2many(
        "qs.lot.recall.destruction", "recall_id", string="Destructions", readonly=True
    )
    unrecovered_ids = fields.One2many(
        "qs.lot.recall.unrecovered", "recall_id", string="Unrecovered Quantities"
    )
    # Read by the recall groups only (CM-13, § 4.1): neither the storekeeper nor the quality
    # controller, nor the journal of the recall.
    cost_ids = fields.One2many(
        "qs.lot.recall.cost", "recall_id", string="Costs", groups=NOTIFICATION_GROUP
    )
    currency_id = fields.Many2one(related="company_id.currency_id")
    cost_total = fields.Monetary(
        string="Total Costs", compute="_compute_cost_total", groups=NOTIFICATION_GROUP
    )
    same_risk_lot_ids = fields.Many2many(
        "stock.lot",
        string="Lots at the Same Risk",
        compute="_compute_same_risk_lot_ids",
        help="Lots made from the recalled lots or from the materials they consumed, as the "
        "stock moves read by the user show them. To recall them, add them to the alert and "
        "open a recall from it again.",
    )

    @api.depends("line_ids.lot_id")
    def _compute_lot_ids(self):
        for recall in self:
            recall.lot_ids = recall.line_ids.lot_id

    def _search_lot_ids(self, operator, value):
        return [("line_ids.lot_id", operator, value)]

    @api.depends("cost_ids.amount")
    def _compute_cost_total(self):
        for recall in self:
            recall.cost_total = sum(recall.cost_ids.mapped("amount"))

    @api.depends("line_ids.lot_id")
    @api.depends_context("uid", "allowed_company_ids")
    def _compute_same_risk_lot_ids(self):
        for recall in self:
            lots = recall.line_ids.lot_id.with_context(
                allowed_company_ids=recall.company_id.ids
            )
            materials = lots._qs_recall_walk(upstream=True)[1].lot_id
            produced = (lots | materials)._qs_recall_walk()[1].lot_id
            recall.same_risk_lot_ids = (produced - lots).with_env(self.env)

    # Opening

    @api.model_create_multi
    def create(self, vals_list):
        """Open a recall from its alert, one per values, in one call each: its lots, their
        dossiers assembled now, its lines, the lots blocked."""
        self.check_access("create")
        # No default of the caller's context reaches the recall nor what its opening creates.
        # A dict replaces the context: `**` would keep the keys clean_context removes.
        # pylint: disable-next=context-overridden
        Recall = super(QsLotRecall, self.with_context(clean_context(self.env.context)))
        recalls = self.browse()
        for vals in vals_list:
            alert, lots, held = self._qs_prepare_opening(vals)
            recall = Recall.create([self._qs_open_values(vals, alert)])
            recall._qs_open(alert, lots, held)
            recalls |= recall
        return recalls.with_env(self.env)

    @api.model
    def _qs_prepare_opening(self, vals):
        """The alert and the lots of a new recall, and the lines of the recalls that hold
        some of the alert's lots already (of this alert, or open in its company)."""
        extra = set(vals) - self._qs_open_fields
        if extra:
            raise AccessError(
                self.env._(
                    "A recall is opened from its alert: %(fields)s are set by the opening.",
                    fields=", ".join(sorted(extra)),
                )
            )
        alert = self.env["qs.lot.recall.alert"].browse(vals.get("alert_id")).exists()
        if not alert:
            raise UserError(self.env._("A recall is opened from an alert."))
        # The opening links the dossiers it assembles to the alert.
        alert.check_access("write")
        # sudo: a recall the user's active companies hide still holds its lots.
        lines = self.env["qs.lot.recall.line"].sudo().search(
            [
                ("lot_id", "in", alert.lot_ids.ids),
                "|",
                ("recall_id.alert_id", "=", alert.id),
                "&",
                ("state", "=", "open"),
                ("company_id", "=", alert.company_id.id),
            ]
        )
        lots = alert.lot_ids - lines.lot_id
        if not lots:
            raise UserError(
                self.env._(
                    "Every lot of alert %(alert)s is already in a recall of this alert or in "
                    "an open recall of its company.",
                    alert=alert.name,
                )
            )
        return alert, lots, lines

    @api.model
    def _qs_open_values(self, vals, alert):
        return {
            **vals,
            "name": self.env["ir.sequence"].next_by_code("qs.lot.recall") or "/",
            "company_id": alert.company_id.id,
            "state": "open",
            "date_open": fields.Datetime.now(),
            "user_id": self.env.uid,
            "date_closed": False,
            "closed_by_id": False,
        }

    def _qs_open(self, alert, lots, held):
        """One dossier and one line per lot, then the lots not blocked yet blocked."""
        self.ensure_one()
        alert, lots = alert.with_env(self.env), lots.with_env(self.env)
        dossiers = {dossier.lot_id: dossier for dossier in alert._qs_assemble_dossiers(lots)}
        # sudo: lines are written by the opening and the closing only, nobody has the right.
        # A line keeps the figures and the date of its dossier: those of the opening,
        # whatever happens to the dossier.
        self.env["qs.lot.recall.line"].sudo().with_context(
            **{RECALL_WRITE_KEY: RECALL_WRITE}
        ).create(
            [
                {
                    "recall_id": self.id,
                    "lot_id": lot.id,
                    "dossier_id": dossiers[lot].id,
                    "dossier_date": dossiers[lot].date,
                    "qty_initial": dossiers[lot].qty_received,
                    "qty_distributed": dossiers[lot].qty_delivered,
                    "qty_in_stock": dossiers[lot].qty_in_stock,
                }
                for lot in lots
            ]
        )
        to_block = lots.filtered(lambda lot: lot.qs_hold_state != "blocked")
        if to_block:
            to_block.with_company(self.company_id)._qs_decide(
                "block", self.env._("Recall %(recall)s opened.", recall=self.name)
            )
        text = self.env._(
            "Recall opened on %(lots)s; lots blocked by the opening: %(blocked)s.",
            lots=", ".join(lots.mapped("display_name")),
            blocked=", ".join(to_block.mapped("display_name")) or self.env._("none"),
        )
        if held:
            text += " " + self.env._(
                "Left out, already in a recall of this alert or in an open recall: %(lots)s.",
                lots=", ".join(
                    f"{line.lot_id.display_name} ({line.recall_id.name})" for line in held
                ),
            )
        self._message_log(body=Markup("<p>%s</p>") % text)

    # Closing

    def write(self, vals):
        writable = (
            {"state"}
            if self.env.su or self.env.context.get(RECALL_WRITE_KEY) is RECALL_WRITE
            else set()
        )
        if (self._qs_server_fields - writable).intersection(vals):
            raise AccessError(
                self.env._(
                    "The lots, the alert, the state and the dates of a recall are set by its "
                    "opening and its closing only."
                )
            )
        # The state is written alone, before anything: with other values, a refusal raised
        # after the closing wrote its figures and the state would leave them written.
        if "state" in vals and len(vals) > 1:
            raise UserError(self.env._("The state of a recall is written alone."))
        if "state" not in vals:
            return super().write(vals)
        # Every write of the state passes here, the superuser's included.
        self._qs_check_closing(vals["state"])
        # Checked open in the database and locked before the first write, its rights and
        # state checked first: a recall another transaction closed is refused here.
        self._qs_touch_open()
        figures = self.line_ids._qs_live_figures()
        # sudo: lines are written by the opening and the closing only, nobody has the right.
        for line, (returned, destroyed, unrecovered) in figures.items():
            line.sudo().with_context(**{RECALL_WRITE_KEY: RECALL_WRITE}).write(
                {
                    "closed_qty_returned": returned,
                    "closed_qty_destroyed": destroyed,
                    "closed_qty_unrecovered": unrecovered,
                }
            )
        result = super().write(
            {**vals, "date_closed": fields.Datetime.now(), "closed_by_id": self.env.uid}
        )
        for recall in self:
            recall._qs_log_closing(figures)
        return result

    def _qs_check_closing(self, state):
        """A recall is only ever closed, once, by Recalls: Executive (the superuser aside),
        when each lot's distributed quantity equals its returned, destroyed and justified
        unrecovered quantities, at the decimal precision Product Unit. The right is refused
        before the state. A localization extends it with its own conditions."""
        if not self.env.su and not self.env.user.has_group(EXECUTIVE_GROUP):
            raise AccessError(self.env._("Only Recalls: Executive closes a recall."))
        if state != "closed" or any(recall.state != "open" for recall in self):
            raise UserError(
                self.env._("An open recall is only ever closed; a closed recall stays closed.")
            )
        for line, (returned, destroyed, unrecovered) in self.line_ids._qs_live_figures().items():
            gap = line.qty_distributed - returned - destroyed - unrecovered
            if line.uom_id.compare(gap, 0.0):
                raise UserError(
                    self.env._(
                        "Recall %(recall)s cannot be closed: lot %(lot)s has %(distributed)s "
                        "distributed for %(returned)s returned, %(destroyed)s destroyed and "
                        "%(unrecovered)s unrecovered with a justification (gap: %(gap)s).",
                        recall=line.recall_id.name,
                        lot=line.lot_id.display_name,
                        distributed=self._qs_format(line.qty_distributed),
                        returned=self._qs_format(returned),
                        destroyed=self._qs_format(destroyed),
                        unrecovered=self._qs_format(unrecovered),
                        gap=self._qs_format(gap),
                    )
                )

    def _qs_log_closing(self, figures):
        self.ensure_one()
        items = Markup().join(
            Markup("<li>%s</li>")
            % self.env._(
                "%(lot)s: %(distributed)s distributed = %(returned)s returned + %(destroyed)s "
                "destroyed + %(unrecovered)s unrecovered",
                lot=line.lot_id.display_name,
                distributed=self._qs_format(line.qty_distributed),
                returned=self._qs_format(figures[line][0]),
                destroyed=self._qs_format(figures[line][1]),
                unrecovered=self._qs_format(figures[line][2]),
            )
            for line in self.line_ids
        )
        self._message_log(
            body=Markup("<p>%s</p><ul>%s</ul>") % (self.env._("Recall closed."), items)
        )

    def _qs_touch_open(self):
        """Called before its first write by every entry point that changes a record of
        these recalls or makes a stock move for them (an unrecovered quantity, a cost, a
        destruction and its wizard, the closing), the superuser's included: refused once a
        recall is closed in the database, and the recall's row updated. Of a closing and
        such a change running at the same time, the later to write fails under the
        repeatable read of Odoo's transactions (and is retried, then sees the other)
        instead of both committing on figures the closing did not check."""
        if not self:
            return
        self.flush_recordset(["state"])
        self.env.cr.execute(
            SQL(
                "UPDATE %s SET write_date = write_date WHERE id IN %s AND state = 'open' "
                "RETURNING id",
                SQL.identifier(self._table),
                tuple(self.ids),
            )
        )
        if len(self.env.cr.fetchall()) != len(self):
            raise UserError(
                self.env._(
                    "A closed recall does not change: its unrecovered quantities, costs and "
                    "destructions are those of its closing."
                )
            )

    def _qs_format(self, quantity):
        return formatLang(self.env, quantity, dp="Product Unit")

    @api.ondelete(at_uninstall=False)
    def _unlink_except_recall(self):
        """A recall is the record of what was recalled: never deleted, whoever asks."""
        raise UserError(self.env._("A recall is never deleted."))

    # Actions

    def action_close(self):
        """Close the recall (Recalls: Executive), its quantities reconciled: checked by
        write, the point every change of its state passes."""
        self.with_context(**{RECALL_WRITE_KEY: RECALL_WRITE}).write({"state": "closed"})
        return True

    def action_record_destruction(self):
        """A destruction at a customer, with its attestation (Recalls: Manager)."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Record a Destruction"),
            "res_model": "qs.lot.recall.destroy",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_recall_id": self.id},
        }

    def _qs_action_open(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Recall"),
            "res_model": self._name,
            "res_id": self.id,
            "views": [(False, "form")],
        }

    # Extension points

    def _qs_notification_values(self):
        """Values a notification prepared from an alert starts with, for these recalls:
        all the open recalls of the alert, in one call, possibly none. None here. A
        localization fills them (the content its authority requires), combining the
        content of every recall in each value."""
        return {}
