# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import logging
from contextlib import contextmanager

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)

HOLD_STATES = [
    ("available", "Available"),
    ("pending", "Pending"),
    ("blocked", "Blocked"),
]
DECISION_TYPES = [
    ("hold", "Hold"),
    ("block", "Block"),
    ("release", "Release"),
    ("derogation", "Derogation"),
]
# Decision type: (states it applies to, state it leads to, group it needs).
DECISION_RULES = {
    "hold": ({"available"}, "pending", "qs_lot_hold.group_lot_hold"),
    "block": ({"available", "pending"}, "blocked", "qs_lot_hold.group_lot_hold"),
    "release": ({"pending", "blocked"}, "available", "qs_lot_hold.group_lot_release"),
    "derogation": (
        {"pending", "blocked"},
        "available",
        "qs_lot_hold.group_lot_release",
    ),
}
# Markers set on the cursor, out of reach of a caller's context:
# - OPERATION_KEY: ids of the moves the dedicated operation is validating;
# - INVENTORY_KEY: Odoo is applying an inventory count (stock.quant._apply_inventory);
# - RESERVING_KEY: a stock move is looking for quants to reserve.
OPERATION_KEY = "qs_lot_hold.operation"
INVENTORY_KEY = "qs_lot_hold.inventory"
RESERVING_KEY = "qs_lot_hold.reserving"


@contextmanager
def cursor_marker(env, key, value):
    """Set a marker on the cursor for the duration of the block."""
    cache = env.cr.cache
    outer = cache.get(key)
    cache[key] = value
    try:
        yield
    finally:
        cache[key] = outer


def hold_elevated(records, operation):
    """`records` with the rights that Odoo's stock writes behind the module's
    own steps need (the state of a move, the quants, a valuation).

    Unchanged for the superuser and for an Inventory User: their own rights,
    other modules' refusals included (tested on the group, not on a right, so
    a restriction on that user is never bypassed).
    A holder of Lot hold without the Inventory User group (a quality user) gets
    them in sudo, on exactly these records, once their own rights allow
    `operation` on them (their companies); anyone else keeps their rights, and
    Odoo refuses."""
    env = records.env
    if env.su or env.user.has_group("stock.group_stock_user"):
        return records
    if not env.user.has_group("qs_lot_hold.group_lot_hold"):
        return records
    records.check_access(operation)
    return records.sudo()


class StockLot(models.Model):
    _inherit = "stock.lot"

    qs_hold_state = fields.Selection(
        HOLD_STATES,
        string="Hold State",
        required=True,
        default="available",
        readonly=True,
        copy=False,
        index=True,
        tracking=True,
        help="A pending or blocked lot is neither reserved nor moved, except by "
        "the dedicated operation and inventory adjustments.",
    )
    qs_hold_decision_ids = fields.One2many(
        "qs.stock.lot.hold.decision", "lot_id", string="Hold Decisions", readonly=True
    )

    @api.model
    def get_view(self, view_id=None, view_type="form", **options):
        """A quality user (Lot hold without inventory rights) gets the hold form
        in place of the standard lot form: the counts that other modules add to
        it (sales, purchases, repairs) read records outside their rights. Any
        other view, and any other user, is unchanged (as hr.employee does for
        a user without HR rights)."""
        if view_type == "form" and self._qs_hold_quality_form_wanted(view_id):
            view_id = self.env.ref("qs_lot_hold.stock_lot_view_form_hold_quality").id
        return super().get_view(view_id, view_type, **options)

    @api.model
    def _qs_hold_quality_form_wanted(self, view_id):
        if self.env.su or self.env.user.has_group("stock.group_stock_user"):
            return False
        if not self.env.user.has_group("qs_lot_hold.group_lot_hold"):
            return False
        return not view_id or view_id == self.env.ref("stock.view_production_lot_form").id

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and (
            "default_qs_hold_state" in self.env.context
            or any("qs_hold_state" in vals for vals in vals_list)
        ):
            raise AccessError(_("The hold state of a lot is set by its decisions only."))
        if not self.env.su:
            # Nor by a default (ir.default, personal or not): born available,
            # then held by its decisions only.
            vals_list = [dict(vals, qs_hold_state="available") for vals in vals_list]
        lots = super().create(vals_list)
        lots.filtered(
            lambda lot: lot.product_id.qs_lot_release_required
        )._qs_apply_decision("hold", _("New lot of a product that requires a release."))
        return lots

    def write(self, vals):
        if "qs_hold_state" in vals and not self.env.su:
            raise AccessError(_("The hold state of a lot is set by its decisions only."))
        return super().write(vals)

    def _qs_decide(self, decision_type, reason):
        """Decision of a user: checks their group and the reason, then applies it."""
        allowed, _target, group = DECISION_RULES[decision_type]
        if not self.env.su and not self.env.user.has_group(group):
            raise AccessError(_("You are not allowed to take this decision on a lot."))
        if not (reason or "").strip():
            raise UserError(_("A decision on a lot needs a reason."))
        for lot in self:
            if lot.qs_hold_state not in allowed:
                raise UserError(
                    _(
                        "This decision does not apply to the current hold state of "
                        "lot %(lot)s.",
                        lot=lot.display_name,
                    )
                )
        self._qs_apply_decision(decision_type, reason)

    def _qs_apply_decision(self, decision_type, reason, own_companies=False):
        """Apply a decision to the lots it concerns, the others are left out.

        Holding or blocking a lot first deletes the lines that the guard would
        refuse, picked ones included, with the user's rights: if another module
        refuses a deletion, the whole decision fails (a quality user's rights
        cover the lines, then Odoo's stock writes run in sudo: hold_elevated).
        With `own_companies`, only
        the lines of the companies the user works in are deleted; those of
        another company stay, refused by the guard while the lot is held."""
        allowed, target, _group = DECISION_RULES[decision_type]
        lots = self.filtered(lambda lot: lot.qs_hold_state in allowed)
        if not lots:
            return
        decisions = [
            {
                "lot_id": lot.id,
                "company_id": (lot.company_id or self.env.company).id,
                "state_from": lot.qs_hold_state,
                "state_to": target,
                "decision_type": decision_type,
                "reason": reason,
                "user_id": self.env.uid,
            }
            for lot in lots
        ]
        # The state and the decisions are written by this method only (sudo).
        lots.sudo().write({"qs_hold_state": target})
        if target != "available":
            # sudo to find every line of the lots, deleted with the user's rights.
            domain = [("lot_id", "in", lots.ids), ("state", "not in", ("done", "cancel"))]
            if own_companies:
                domain.append(("company_id", "in", self.env.companies.ids))
            lines = self.env["stock.move.line"].sudo().search(domain)._qs_hold_guarded()
            hold_elevated(lines.sudo(False), "unlink").unlink()
        self.env["qs.stock.lot.hold.decision"].sudo().create(decisions)

    @api.model
    def _cron_qs_block_expired(self):
        """Block, once, the lots in stock whose removal date has passed."""
        reason = _("Removal date passed.")
        for lot in self._qs_expired_lots_to_block():
            # Lot by lot: a module that refuses one lot's block leaves that lot
            # alone, reported, instead of undoing the whole run, every run.
            try:
                with self.env.cr.savepoint():
                    lot._qs_apply_decision("block", reason)
            except UserError as error:
                _logger.warning(
                    "Lot %s is past its removal date but was not blocked: %s",
                    lot.display_name,
                    error,
                )

    @api.model
    def _qs_expired_lots_to_block(self):
        """Lots the removal-date cron blocks. The cron runs as the superuser:
        another module's guard on the lines it deletes does not apply, a module
        that must keep a lot out of it filters it here."""
        lots = self.search(
            [
                ("removal_date", "<=", fields.Datetime.now()),
                ("qs_hold_state", "!=", "blocked"),
                ("product_qty", ">", 0),
            ]
        )
        # A lot blocked after its removal date and released since stays released.
        return lots.filtered(
            lambda lot: not lot.qs_hold_decision_ids.filtered(
                lambda d: d.decision_type == "block" and d.date >= lot.removal_date
            )
        )
