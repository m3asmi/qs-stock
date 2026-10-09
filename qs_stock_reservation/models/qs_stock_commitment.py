# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import _, api, fields, models
from odoo.exceptions import UserError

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
            raise UserError(
                env._(
                    "Only inventory administrators release or cancel a stock commitment."
                )
            )
    elif new_state == "committed":
        if not env.user.has_group("qs_stock_reservation.group_stock_commitment"):
            raise UserError(env._("Only stock commitment users commit stock."))
    elif new_state == "handed_over":
        # Set by the handover to a stock move (next task), never by hand.
        raise UserError(env._("A commitment is handed over only by its stock move."))


class QsStockCommitment(models.Model):
    _name = "qs.stock.commitment"
    _inherit = ["mail.thread"]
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

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("state", "draft") != "draft":
                raise UserError(_("A stock commitment is created in draft."))
            if not vals.get("name") or vals["name"] == _("New"):
                company = self.env["res.company"].browse(
                    vals.get("company_id") or self.env.company.id
                )
                vals["name"] = self.env["ir.sequence"].with_company(
                    company
                ).next_by_code("qs.stock.commitment") or _("New")
        return super().create(vals_list)

    def write(self, vals):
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
        res = super().write(vals)
        if "state" in vals:
            lines.write({"state": new_state})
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

    def _check_lines_editable(self):
        for commitment in self:
            if commitment.state != "draft":
                raise UserError(
                    _(
                        "%(name)s is no longer a draft: its lines cannot be added, "
                        "removed or changed. Release it and commit again.",
                        name=commitment.name,
                    )
                )
