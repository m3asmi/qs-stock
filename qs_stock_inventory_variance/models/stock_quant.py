# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from contextlib import contextmanager

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL, float_compare

VALIDATOR_GROUP = "qs_stock_inventory_variance.group_inventory_variance_validator"
# Written by the module only, from the user who writes the counted quantity of a
# campaign line: never from a value, a default or a context key of the caller.
COUNT_FIELDS = {
    "qs_counter_id",
    "qs_first_count_qty",
    "qs_recount_user_id",
    "qs_count_user_ids",
    "qs_recount_required",
}
# Markers set on the cursor, out of reach of a caller's context:
# - FLOW_KEY: Odoo or OCA run a flow the module wraps (an application, a clear, a
#   change of campaign state): their writes of the counted quantity are not count
#   entries, and they may move a quant in or out of its campaign;
# - VARIANCE_KEY: {quant id: variance id} while an application creates its moves.
FLOW_KEY = "qs_stock_inventory_variance.flow"
VARIANCE_KEY = "qs_stock_inventory_variance.variances"
# - ZERO_CLEANUP_KEY: Odoo deletes the empty quants (stock.quant._unlink_zero_quants).
ZERO_CLEANUP_KEY = "qs_stock_inventory_variance.zero_cleanup"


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


class StockQuant(models.Model):
    _inherit = "stock.quant"

    qs_counter_id = fields.Many2one(
        "res.users",
        string="Counted By",
        readonly=True,
        help="User who wrote the count of this line in its inventory campaign.",
    )
    qs_first_count_qty = fields.Float(
        string="First Count", digits="Product Unit", readonly=True
    )
    qs_recount_user_id = fields.Many2one(
        "res.users", string="Recounted By", readonly=True
    )
    qs_count_user_ids = fields.Many2many(
        "res.users",
        "qs_stock_quant_count_user_rel",
        "quant_id",
        "user_id",
        string="Counts Entered By",
        readonly=True,
    )
    qs_recount_required = fields.Boolean(
        string="Recount Required",
        readonly=True,
        help="A count of this line went beyond the recount threshold during its "
        "campaign: it needs a recount, and the campaign a variance validator who "
        "counted none of these lines.",
    )
    qs_variance_reason_id = fields.Many2one(
        "qs.stock.variance.reason", string="Variance Reason", check_company=True
    )
    qs_variance_percent = fields.Float(
        string="Variance (%)",
        digits=(16, 2),
        compute="_compute_qs_variance_percent",
    )

    qs_recount_waiting = fields.Boolean(
        string="Waiting for a Recount", compute="_compute_qs_recount_waiting"
    )

    @api.depends("inventory_quantity", "inventory_quantity_set", "quantity")
    def _compute_qs_variance_percent(self):
        for quant in self:
            quant.qs_variance_percent = quant._qs_percent(quant._qs_current_variance())

    @api.depends(
        "inventory_quantity",
        "inventory_quantity_set",
        "quantity",
        "qs_recount_required",
        "current_inventory_id",
    )
    def _compute_qs_recount_waiting(self):
        for quant in self:
            quant.qs_recount_waiting = bool(
                quant.current_inventory_id
                and quant.inventory_quantity_set
                and quant._qs_is_recount()
            )

    @api.model_create_multi
    def create(self, vals_list):
        given = {
            key.removeprefix("default_")
            for key, value in self.env.context.items()
            if key.startswith("default_") and value
        }.union(*({name for name, value in vals.items() if value} for vals in vals_list))
        self._qs_check_protected(given, "current_inventory_id" in given)
        quants = super().create([self._qs_with_initial_count(vals) for vals in vals_list])
        if not self.env.cr.cache.get(FLOW_KEY):
            # A quant created with its count (a product found where none was
            # expected): the count joins the campaign whose scope holds it. The
            # inventory mode writes the count after creating, through write.
            counted = quants.filtered(
                lambda quant: quant.inventory_quantity_set and not quant.qs_count_user_ids
            )
            counted._qs_link_to_campaigns()
            counted.filtered("current_inventory_id")._qs_record_count({})
        return quants

    def write(self, vals):
        self._qs_check_protected(
            vals.keys(),
            "current_inventory_id" in vals
            and any(
                quant.current_inventory_id.id != (vals["current_inventory_id"] or False)
                for quant in self
            ),
        )
        if self._qs_is_count_entry(vals):
            self.filtered(lambda quant: not quant.current_inventory_id)._qs_link_to_campaigns()
            lines = self.filtered("current_inventory_id")
            recounts = lines.filtered(lambda quant: quant._qs_is_recount())
            recounts._qs_record_recount()
            (lines - recounts)._qs_record_count(vals)
        return super().write(vals)

    def action_qs_confirm_recount(self):
        """The current user recounted these lines and found their counted quantity
        again: the recount is recorded without changing the quantity."""
        self.check_access("write")
        waiting = self.filtered(
            lambda quant: quant.current_inventory_id
            and quant.inventory_quantity_set
            and quant._qs_is_recount()
        )
        if waiting != self:
            raise UserError(
                self.env._(
                    "%s does not wait for a recount.", (self - waiting)[:1]._qs_line_name()
                )
            )
        waiting._qs_record_recount()

    def action_clear_inventory_quantity(self):
        # Clearing a count is not a count entry: the line keeps the users who
        # entered its counts and whether one went beyond the threshold.
        with cursor_marker(self.env, FLOW_KEY, True):
            return super().action_clear_inventory_quantity()

    @api.model
    def _get_inventory_fields_write(self):
        return super()._get_inventory_fields_write() + ["qs_variance_reason_id"]

    def _apply_inventory(self, date=None):
        # Every application ends here: the line's Apply button, the Apply and
        # Apply All wizards, the conflict wizard, an on-hand quantity set directly.
        (self - self.filtered("current_inventory_id"))._qs_check_outside_campaigns()
        lines = self.filtered("current_inventory_id")
        lines._qs_align_variance()
        lines._qs_check_application()
        variances = lines._qs_create_variances()
        mapping = dict(zip(lines.ids, variances.ids, strict=True))
        with (
            cursor_marker(self.env, FLOW_KEY, True),
            cursor_marker(self.env, VARIANCE_KEY, mapping),
        ):
            res = super()._apply_inventory(date)
        variances._set_moves()
        lines.exists()._qs_reset_count()
        return res

    def unlink(self):
        # During the native cleanup of empty quants, a campaign line that carries a
        # count or its counting history stays: deleting it would erase who counted.
        quants = self
        if self.env.cr.cache.get(ZERO_CLEANUP_KEY):
            quants -= self._qs_counted_in_campaign()
        return super(StockQuant, quants).unlink()

    @api.model
    def _unlink_zero_quants(self):
        with cursor_marker(self.env, ZERO_CLEANUP_KEY, True):
            return super()._unlink_zero_quants()

    def _qs_counted_in_campaign(self):
        return self.filtered(
            lambda quant: quant.current_inventory_id
            and (
                quant.inventory_quantity_set
                or quant.qs_recount_required
                or quant.qs_count_user_ids
            )
        )

    @api.model
    def _merge_quants(self):
        # The native merge sums the counted quantities into the oldest quant and
        # deletes the others in SQL: their counts must not lose who entered them.
        self._qs_merge_counts()
        return super()._merge_quants()

    @api.model
    def _qs_merge_counts(self):
        """Carry onto the quant each duplicate group keeps (the oldest) the campaign,
        the users who entered counts and the reason of the quants merged into it; a
        merged count that changes its counted quantity needs a new recount."""
        self.flush_model()
        where = SQL()
        if self._ids:
            where = SQL(
                "WHERE location_id IN %s AND product_id IN %s",
                tuple(self.location_id.ids),
                tuple(self.product_id.ids),
            )
        # SQL: the same grouping as the native merge, which is SQL too.
        self.env.cr.execute(
            SQL(
                """SELECT array_agg(id ORDER BY id) FROM stock_quant %s
                GROUP BY product_id, company_id, location_id, lot_id, package_id, owner_id
                HAVING count(id) > 1""",
                where,
            )
        )
        for (ids,) in self.env.cr.fetchall():
            # sudo: the count fields are written by the module only.
            survivor, merged = self.sudo().browse(ids[0]), self.sudo().browse(ids[1:])
            if merged.filtered(
                lambda quant: quant.qs_count_user_ids or quant.current_inventory_id
            ):
                survivor._qs_absorb_counts(merged)

    def _qs_absorb_counts(self, merged):
        self.ensure_one()
        vals = {"qs_count_user_ids": [Command.link(uid) for uid in merged.qs_count_user_ids.ids]}
        if not self.current_inventory_id and merged.current_inventory_id:
            vals.update(
                {"current_inventory_id": merged.current_inventory_id[:1].id, "to_do": True}
            )
        for name in ("qs_counter_id", "qs_variance_reason_id"):
            if not self[name] and merged[name]:
                vals[name] = merged[name][:1].id
        counted = merged.filtered("inventory_quantity_set")
        if counted:
            # The merged count stays a pending count of the campaign: the survivor is
            # counted, with the first count of a merged-in quant when it had none.
            vals["inventory_quantity_set"] = True
            if not self.qs_counter_id:
                vals["qs_first_count_qty"] = counted[0].qs_first_count_qty
        # Any merged-in count, a count of zero included, changes what was recounted.
        if counted or any(not quant.uom_id.is_zero(quant.inventory_quantity) for quant in merged):
            vals.update({"qs_recount_required": True, "qs_recount_user_id": False})
        elif any(merged.mapped("qs_recount_required")):
            vals["qs_recount_required"] = True
        campaign = self.current_inventory_id or merged.current_inventory_id[:1]
        with cursor_marker(self.env, FLOW_KEY, True):
            self.write(vals)
            if campaign:
                campaign.stock_quant_ids = [Command.link(self.id)]

    def _get_inventory_move_values(
        self, qty, location_id, location_dest_id, package_id=False, package_dest_id=False
    ):
        values = super()._get_inventory_move_values(
            qty, location_id, location_dest_id, package_id, package_dest_id
        )
        variance_id = (self.env.cr.cache.get(VARIANCE_KEY) or {}).get(self.id)
        if variance_id:
            values["qs_inventory_variance_id"] = variance_id
        return values

    # ------------------------------------------------------------------
    # Counts
    # ------------------------------------------------------------------

    def _qs_check_protected(self, names, campaign_change):
        if self.env.su:
            return
        if COUNT_FIELDS & set(names):
            raise AccessError(
                self.env._(
                    "Who counted an inventory line is recorded from the user who writes "
                    "its counted quantity, never given."
                )
            )
        if campaign_change and not self.env.cr.cache.get(FLOW_KEY):
            raise AccessError(
                self.env._(
                    "A quant joins or leaves an inventory campaign through the "
                    "campaign's own actions only."
                )
            )

    @api.model
    def _qs_with_initial_count(self, vals):
        """``vals`` with each count field and the campaign link it does not carry at
        their initial value: for every caller, the superuser and sudo included (sudo
        keeps the uid and its personal ir.default), no personal default fills them.
        A value sent in vals is kept (refused outside the superuser and the module's
        flows). The values Odoo creates in inventory mode are left as they are: Odoo
        refuses any other field there, and creates the quant through a sudo create
        that comes back here."""
        if self._is_inventory_mode() and (
            "inventory_quantity" in vals or "inventory_quantity_auto_apply" in vals
        ):
            return vals
        return {
            "qs_counter_id": False,
            "qs_first_count_qty": 0.0,
            "qs_recount_user_id": False,
            "qs_count_user_ids": [],
            "qs_recount_required": False,
            "current_inventory_id": False,
            **vals,
        }

    def _qs_is_count_entry(self, vals):
        """Writing the counted quantity, or marking the line counted with the
        quantity it holds, is a count entry, unless a flow the module wraps does it."""
        return (
            "inventory_quantity" in vals or vals.get("inventory_quantity_set")
        ) and not self.env.cr.cache.get(FLOW_KEY)

    def _qs_record_count(self, vals):
        """The current user counts these campaign lines: the quantity written in
        ``vals``, or the one each line holds."""
        uid = self.env.uid
        for quantity, quants in self.grouped(
            lambda quant: vals.get("inventory_quantity", quant.inventory_quantity) or 0.0
        ).items():
            beyond = quants.filtered(
                lambda quant, qty=quantity: quant._qs_is_beyond(qty - quant.quantity)
            )
            # sudo: the count fields are written by the module only.
            quants.sudo().write(
                {
                    "qs_counter_id": uid,
                    "qs_first_count_qty": quantity,
                    "qs_count_user_ids": [Command.link(uid)],
                }
            )
            beyond.sudo().write({"qs_recount_required": True})

    def _qs_record_recount(self):
        """The current user recounts these campaign lines."""
        if not self:
            return
        uid = self.env.uid
        # sudo: the count fields are written by the module only.
        self.sudo().write(
            {
                "qs_recount_user_id": uid,
                "qs_recount_required": True,
                "qs_count_user_ids": [Command.link(uid)],
            }
        )

    def _qs_reset_count(self):
        """End the count cycle of these lines (applied, or released by their campaign)."""
        started = self.filtered(
            lambda quant: quant.qs_count_user_ids or quant.qs_variance_reason_id
        )
        # sudo: the count fields are written by the module only.
        started.sudo().write(
            {
                "qs_counter_id": False,
                "qs_first_count_qty": 0.0,
                "qs_recount_user_id": False,
                "qs_count_user_ids": [Command.clear()],
                "qs_recount_required": False,
                "qs_variance_reason_id": False,
            }
        )

    def _qs_percent(self, variance):
        """``variance`` in percent of the on-hand quantity; any variance on a zero
        on-hand quantity counts as 100 %."""
        self.ensure_one()
        if self.uom_id.is_zero(variance):
            return 0.0
        if self.uom_id.is_zero(self.quantity):
            return 100.0 if variance > 0 else -100.0
        return variance / abs(self.quantity) * 100

    def _qs_is_beyond(self, variance):
        self.ensure_one()
        threshold = self.current_inventory_id.company_id.qs_inventory_recount_threshold
        return (
            float_compare(abs(self._qs_percent(variance)), threshold, precision_digits=2)
            > 0
        )

    def _qs_is_recount(self):
        """A count entry is a recount when the line already went beyond the
        threshold in its campaign, or when its recorded count does now that the
        on-hand quantity has moved."""
        self.ensure_one()
        return self.qs_recount_required or bool(
            self.qs_counter_id
            and self.inventory_quantity_set
            and self._qs_is_beyond(self.inventory_quantity - self.quantity)
        )

    def _qs_needs_validation(self):
        """Beyond the threshold at one of its counts, or against the on-hand quantity
        now."""
        self.ensure_one()
        return self.qs_recount_required or self._qs_is_beyond(self._qs_current_variance())

    def _qs_current_variance(self):
        """Counted quantity less the on-hand quantity now. The stored
        inventory_diff_quantity does not follow the on-hand quantity (it depends on
        the count only) and goes stale after a move."""
        self.ensure_one()
        return self.inventory_quantity - self.quantity if self.inventory_quantity_set else 0.0

    def _qs_align_variance(self):
        """Before a campaign line is applied, the variance Odoo moves is the count
        against the on-hand quantity now, as the conflict wizard's Keep Counted
        Quantity sets it: the checks, the move and the kept variance agree."""
        stale = self.filtered(
            lambda quant: quant.inventory_quantity_set
            and quant.uom_id.compare(
                quant.inventory_diff_quantity, quant._qs_current_variance()
            )
        )
        with cursor_marker(self.env, FLOW_KEY, True):
            for quant in stale:
                # sudo: a computed field Odoo itself rewrites in that wizard.
                quant.sudo().inventory_diff_quantity = quant._qs_current_variance()

    def _qs_line_name(self):
        self.ensure_one()
        return " - ".join(
            filter(
                None,
                [
                    self.product_id.display_name,
                    self.lot_id.name,
                    self.location_id.display_name,
                ],
            )
        )

    # ------------------------------------------------------------------
    # Application
    # ------------------------------------------------------------------

    def _qs_check_application(self):
        """Refuse to apply campaign lines that are not ready, or by a user who may not."""
        for quant in self:
            campaign = quant.current_inventory_id
            if not (quant.inventory_quantity_set and quant.qs_counter_id):
                raise UserError(
                    self.env._(
                        "%(line)s has no count entered in %(campaign)s: count it "
                        "before applying it.",
                        line=quant._qs_line_name(),
                        campaign=campaign.display_name,
                    )
                )
            if (
                not quant.uom_id.is_zero(quant._qs_current_variance())
                and quant.qs_variance_reason_id.company_id != campaign.company_id
            ):
                raise UserError(
                    self.env._(
                        "%(line)s differs from the on-hand quantity: give it a variance "
                        "reason of %(company)s before applying it.",
                        line=quant._qs_line_name(),
                        company=campaign.company_id.display_name,
                    )
                )
            if quant._qs_needs_validation() and not quant.qs_recount_user_id:
                raise UserError(
                    self.env._(
                        "%s varies by more than the recount threshold: a recount must be "
                        "entered before applying it.",
                        quant._qs_line_name(),
                    )
                )
        self._qs_check_validator()

    def _qs_check_validator(self):
        """A campaign carrying counted lines beyond the threshold is applied only by
        a variance validator who entered none of their counts: the lines still to
        apply, and those already applied (kept as variances)."""
        user = self.env.user
        for campaign in self.current_inventory_id:
            # sudo: every line of the campaign counts, whatever the user sees; a
            # cleared count beyond the threshold too (it keeps its mark and counters).
            counted = self.sudo().search(
                [
                    ("current_inventory_id", "=", campaign.id),
                    "|",
                    ("inventory_quantity_set", "=", True),
                    ("qs_recount_required", "=", True),
                ]
            )
            beyond = counted.filtered(lambda quant: quant._qs_needs_validation())
            applied = campaign.sudo().qs_variance_line_ids.filtered("recount_required")
            if not (beyond or applied):
                continue
            counters = beyond.qs_count_user_ids | applied.count_user_ids
            if not user.has_group(VALIDATOR_GROUP) or user in counters:
                names = [quant._qs_line_name() for quant in beyond] + [
                    variance._line_name() for variance in applied
                ]
                raise AccessError(
                    self.env._(
                        "%(campaign)s has lines beyond the recount threshold "
                        "(%(lines)s): only a member of Inventory variances / Validation "
                        "who counted or recounted none of them applies it.",
                        campaign=campaign.display_name,
                        lines=", ".join(names),
                    )
                )

    def _qs_campaigns_in_scope(self):
        """{quant: campaign} for these quants that fall in the scope of an in-progress
        campaign of their company, as OCA selects the quants of a campaign
        (stock.inventory._get_quants)."""
        result = {}
        # sudo: a campaign's scope does not depend on what the user sees.
        campaigns = self.env["stock.inventory"].sudo().search(
            [("state", "=", "in_progress"), ("company_id", "in", self.company_id.ids)]
        )
        for campaign in campaigns:
            for quant in self & campaign._get_quants(campaign.location_ids):
                result.setdefault(quant, campaign)
        return result

    def _qs_link_to_campaigns(self):
        """Tie these quants, counted outside any campaign, to the in-progress
        campaign whose scope holds them, as OCA's Begin Adjustments does."""
        if not self:
            return
        with cursor_marker(self.env, FLOW_KEY, True):
            for quant, campaign in self._qs_campaigns_in_scope().items():
                # sudo: only the campaign's flows change the link.
                quant.sudo().write({"current_inventory_id": campaign.id, "to_do": True})
                campaign.sudo().stock_quant_ids = [Command.link(quant.id)]

    def _qs_check_outside_campaigns(self):
        """Refuse to apply a count left outside a campaign whose scope holds it."""
        in_scope = self._qs_campaigns_in_scope()
        if in_scope:
            quant, campaign = next(iter(in_scope.items()))
            raise UserError(
                self.env._(
                    "%(line)s lies in the scope of %(campaign)s, in progress: count it "
                    "in that campaign.",
                    line=quant._qs_line_name(),
                    campaign=campaign.display_name,
                )
            )

    def _qs_create_variances(self):
        # sudo: variances are written by the module only.
        return (
            self.env["qs.stock.inventory.variance"]
            .sudo()
            .create([quant._qs_variance_values() for quant in self])
        )

    def _qs_variance_values(self):
        self.ensure_one()
        campaign = self.current_inventory_id
        return {
            "inventory_id": campaign.id,
            "company_id": campaign.company_id.id,
            "applied_by_id": self.env.uid,
            "product_id": self.product_id.id,
            "product_categ_id": self.product_id.categ_id.id,
            "lot_id": self.lot_id.id,
            "location_id": self.location_id.id,
            "theoretical_qty": self.quantity,
            "counted_qty": self.inventory_quantity,
            # Aligned with the count by _qs_align_variance: the quantity Odoo moves.
            "variance_qty": self.inventory_diff_quantity,
            "variance_percent": self._qs_percent(self.inventory_diff_quantity),
            "first_count_qty": self.qs_first_count_qty,
            "counter_id": self.qs_counter_id.id,
            "recount_user_id": self.qs_recount_user_id.id,
            "count_user_ids": [Command.set(self.qs_count_user_ids.ids)],
            "recount_required": self._qs_needs_validation(),
            "reason_id": self.qs_variance_reason_id.id,
        }
