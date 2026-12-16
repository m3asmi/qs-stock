# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import clean_context

from .company_sequence import next_company_number, with_defaults

COMMITMENT_STATES = [
    ("draft", "Draft"),
    ("committed", "Committed"),
    ("handed_over", "Handed Over"),
    ("released", "Released"),
    ("cancelled", "Cancelled"),
]

# Every state change, by write or by button, goes through
# check_commitment_state_change(): no way back to draft, no way out of a
# final state.
_TRANSITIONS = {
    "draft": {"committed", "cancelled"},
    "committed": {"handed_over", "released", "cancelled"},
}

# Set by the sequence and the workflow only.
_WORKFLOW_FIELDS = {"name", "state"}

# Marks, for the superuser only, the partial handover of a committed line: its
# handed part becomes a line of its own, its rest stays committed.
HANDOVER_SPLIT_KEY = "qs_stock_reservation.handover_split"


def reset_workflow_defaults(model, defaults, fnames):
    """Give each of ``fnames`` its field's own default, or none: neither a
    ``default_*`` context key nor a personal ir.default of the caller fills a
    field that only the workflow sets."""
    for fname in fnames:
        field = model._fields[fname]
        if field.default:
            defaults[fname] = field.default(model)
        else:
            defaults.pop(fname, None)
    return defaults


def check_commitment_state_change(records, new_state):
    """Refuse a state change of commitments or commitment lines that the
    lifecycle or the user's groups do not allow. Lines already in
    ``new_state`` are left aside by the caller."""
    if not records:
        return
    env = records.env
    labels = dict(records._fields["state"]._description_selection(env))
    for record in records:
        if new_state not in _TRANSITIONS.get(record.state, set()):
            raise UserError(
                env._(
                    "%(record)s cannot go from %(old)s to %(new)s.",
                    record=record.display_name,
                    old=labels[record.state],
                    new=labels.get(new_state, new_state),
                )
            )
    if env.su:
        return
    if new_state in ("released", "cancelled"):
        if not env.user.has_group("stock.group_stock_manager"):
            authors = records.mapped(
                lambda r: r.user_id if r._name == "qs.stock.commitment"
                else r.commitment_id.user_id
            )
            if authors != env.user:
                raise UserError(
                    env._(
                        "Only its author or an inventory administrator releases or "
                        "cancels a stock commitment."
                    )
                )
    elif new_state == "committed":
        if not env.user.has_group("qs_stock_reservation.group_stock_commitment"):
            raise UserError(env._("Only stock commitment users commit stock."))
    elif new_state == "handed_over":
        # Set by the handover to a stock move (next task), never by hand.
        raise UserError(env._("A commitment is handed over only by its stock move."))


def check_commitment_write_rights(records, vals):
    """Refuse a change of commitments or commitment lines by a user outside
    the Stock Commitments privilege (an inventory administrator), except the
    state, which check_commitment_state_change() limits to a release or a
    cancel for him, and the chatter."""
    env = records.env
    if env.su or not records:
        return
    changed = [
        fname
        for fname in vals
        if fname != "state"
        and not fname.startswith(("message_", "activity_", "website_message_"))
    ]
    if changed and not env.user.has_group("qs_stock_reservation.group_stock_commitment"):
        raise AccessError(
            env._(
                "Changing a stock commitment needs the Stock Commitments privilege: an "
                "inventory administrator only releases or cancels it."
            )
        )


class QsStockCommitment(models.Model):
    _name = "qs.stock.commitment"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _description = "Stock Commitment"
    _order = "id desc"
    _check_company_auto = True

    name = fields.Char(
        string="Reference",
        required=True,
        readonly=True,
        copy=False,
        default=lambda self: _("New"),
    )
    company_id = fields.Many2one(
        "res.company",
        required=True,
        index=True,
        default=lambda self: self.env.company,
        tracking=True,
    )
    user_id = fields.Many2one(
        "res.users",
        string="Author",
        required=True,
        default=lambda self: self.env.user,
        tracking=True,
    )
    partner_id = fields.Many2one("res.partner", string="Partner", tracking=True)
    res_model = fields.Char(
        string="Source Model",
        index=True,
        help="Model of the document the stock is committed to.",
    )
    res_id = fields.Many2oneReference(
        string="Source Record",
        model_field="res_model",
        index=True,
        help="Record of the document the stock is committed to.",
    )
    origin = fields.Char(help="Displayed reference of the source document.")
    alert_date = fields.Date(
        tracking=True,
        help="Date from which the commitment is flagged for review. "
        "A commitment is never released automatically.",
    )
    state = fields.Selection(
        COMMITMENT_STATES,
        required=True,
        readonly=True,
        copy=False,
        default="draft",
        tracking=True,
    )
    line_ids = fields.One2many(
        "qs.stock.commitment.line", "commitment_id", string="Lines", copy=True
    )

    @api.model
    def default_get(self, fields):
        defaults = super().default_get(fields)
        return reset_workflow_defaults(self, defaults, _WORKFLOW_FIELDS & set(fields))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("state", "draft") != "draft":
                raise UserError(_("A stock commitment is created in draft."))
            if not self.env.su:
                # The author decides who releases or cancels: always the caller,
                # written in vals so that neither a sent value, a default_* key
                # nor a personal default names another. Server code, as the
                # superuser, names the user it acts for.
                vals["user_id"] = self.env.uid
            if not vals.get("name") or vals["name"] == _("New"):
                company_id = with_defaults(self, vals, ["company_id"]).get("company_id")
                company = self.env["res.company"].browse(company_id) or self.env.company
                vals["name"] = next_company_number(
                    self.env, "qs.stock.commitment", company
                ) or _("New")
        return super().create(vals_list)

    def write(self, vals):
        check_commitment_write_rights(self, vals)
        self._check_author_unchanged(vals)
        # The company is fixed at creation: another company means another commitment.
        if (
            "company_id" in vals
            and not self.env.su
            and any(c.company_id.id != vals["company_id"] for c in self)
        ):
            raise UserError(_("The company of a stock commitment cannot be changed."))
        self._check_header_editable(vals)
        new_state = vals.get("state")
        if "state" in vals:
            changing = self.filtered(lambda c: c.state != new_state)
            check_commitment_state_change(changing, new_state)
            if new_state == "committed":
                empty = changing.filtered(lambda c: not c.line_ids)
                if empty:
                    raise UserError(
                        _("%(name)s has no line to commit.", name=empty[0].name)
                    )
            # Every line makes the same change, or nothing is written.
            lines = changing.line_ids.filtered(lambda line: line.state != new_state)
            if new_state == "handed_over" and lines:
                # Handed over line by line; the commitment follows its last line.
                raise UserError(
                    _(
                        "%(name)s is handed over once all its lines are.",
                        name=lines.commitment_id[:1].name,
                    )
                )
            check_commitment_state_change(lines, new_state)
            # The stock follows the state, whatever path wrote it. The caller's
            # default_* keys (default_state of a commitment action) never reach
            # the reservations and their stock moves.
            # A dict replaces the context: `**` would keep the keys clean_context removes.
            # pylint: disable-next=context-overridden
            stock_side = changing.with_context(clean_context(self.env.context))
            if new_state == "committed":
                stock_side._reserve_stock()
            elif new_state in ("released", "cancelled"):
                stock_side._release_stock()
        res = super().write(vals)
        if "state" in vals:
            lines.write({"state": new_state})
            if new_state == "committed" and "alert_date" not in vals:
                changing._set_default_alert_date()
        if "company_id" in vals:
            # The lines' company follows the header: their lot and location
            # must still match it.
            self.line_ids._check_company()
        return res

    @api.ondelete(at_uninstall=False)
    def _unlink_only_draft_or_cancelled(self):
        if any(c.state not in ("draft", "cancelled") for c in self):
            raise UserError(_("Only a draft or cancelled stock commitment is deleted."))

    def action_commit(self):
        self.write({"state": "committed"})
        return True

    def action_release(self):
        self.write({"state": "released"})
        return True

    def action_cancel(self):
        self.write({"state": "cancelled"})
        return True

    @api.model
    def _cron_alert_review(self):
        """Ask the author of every committed commitment past its alert date to
        review it, once while the activity is open. Never releases anything."""
        today = fields.Date.context_today(self)
        commitments = self.search(
            [("state", "=", "committed"), ("alert_date", "<=", today)]
        )
        if not commitments:
            return
        review = self.env.ref("qs_stock_reservation.mail_activity_type_commitment_review")
        open_alerts = self.env["mail.activity"].search(
            [
                ("res_model", "=", self._name),
                ("res_id", "in", commitments.ids),
                ("activity_type_id", "=", review.id),
            ]
        )
        # One open alert per commitment, whoever it was reassigned to.
        alerted = set(open_alerts.mapped("res_id"))
        for commitment in commitments:
            if commitment.id in alerted:
                continue
            commitment.activity_schedule(
                "qs_stock_reservation.mail_activity_type_commitment_review",
                date_deadline=commitment.alert_date,
                summary=_("To review"),
                note=_(
                    "The alert date of this stock commitment has passed: release it "
                    "or set a later alert date."
                ),
                user_id=commitment.user_id.id,
            )

    def _check_author_unchanged(self, vals):
        # The author is set at creation, in every state, except by the superuser.
        if self.env.su or "user_id" not in vals:
            return
        changed = self.filtered(lambda c: c.user_id.id != vals["user_id"])
        if changed:
            raise AccessError(
                _(
                    "%(author)s is the author of %(name)s: the author of a stock "
                    "commitment is set at its creation and never changes.",
                    author=changed[0].user_id.display_name,
                    name=changed[0].name,
                )
            )

    def _check_header_editable(self, vals):
        # Out of draft, only the state (through its transitions), the alert
        # date and the chatter change, except for the superuser.
        if self.env.su:
            return
        frozen = [
            fname
            for fname in vals
            if fname not in ("state", "alert_date")
            and not fname.startswith(("message_", "activity_", "website_message_"))
        ]
        locked = self.filtered(lambda c: c.state != "draft")
        if frozen and locked:
            raise UserError(
                _(
                    "%(name)s is no longer a draft: only its alert date can change. "
                    "Release it and commit again.",
                    name=locked[0].name,
                )
            )

    def _reserve_stock(self, lines=None):
        """Reserve every line (all the lines of the commitments by default) in
        full, or nothing: a line short of stock raises and the savepoint drops
        the reservations already made."""
        lines = self.line_ids if lines is None else lines
        # sudo: the committing user's group was checked by
        # check_commitment_state_change(); reservations are system records.
        reservations_env = self.env["stock.reservation"].sudo()
        with self.env.cr.savepoint():
            reservations = reservations_env.create(
                [line._prepare_reservation_vals() for line in lines]
            )
            reservations.reserve()
            for line, reservation in zip(lines, reservations, strict=True):
                if reservation.state != "assigned":
                    raise UserError(
                        _(
                            "%(name)s cannot be committed: %(product)s, lot %(lot)s, "
                            "%(requested)s %(uom)s requested, %(available)s %(uom)s "
                            "available in %(location)s.",
                            name=line.commitment_id.name,
                            product=line.product_id.display_name,
                            lot=line.lot_id.name or _("any"),
                            requested=line.quantity,
                            available=reservation.quantity,
                            uom=line.uom_id.name,
                            location=line.location_id.display_name,
                        )
                    )
                line.sudo().reservation_id = reservation

    def _release_stock(self):
        reservations = self.line_ids.reservation_id.filtered(
            lambda r: r.state != "cancel"
        )
        # sudo: the author or administrator was checked by
        # check_commitment_state_change().
        reservations.sudo().release_reserve()

    def _set_default_alert_date(self):
        today = fields.Date.context_today(self)
        for commitment in self.filtered(lambda c: not c.alert_date):
            days = commitment.company_id.qs_commitment_alert_days
            commitment.alert_date = fields.Date.add(today, days=days)

    def _check_lines_editable(self):
        if self.env.su and self.env.context.get(HANDOVER_SPLIT_KEY):
            return
        for commitment in self:
            if commitment.state != "draft":
                raise UserError(
                    _(
                        "%(name)s is no longer a draft: its lines cannot be added, "
                        "removed or changed. Release it and commit again.",
                        name=commitment.name,
                    )
                )
