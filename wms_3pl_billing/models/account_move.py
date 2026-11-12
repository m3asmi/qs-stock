# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
import logging
from contextlib import contextmanager

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, format_date

from ._evidence_capability import (
    has_evidence_write_capability,
    has_prior_credit_netting_capability,
    with_evidence_write_capability,
    with_prior_credit_netting_capability,
)
from .contract_line import WMS_QTY_TYPE_KEYS

_logger = logging.getLogger(__name__)

# The lines of a month-end draft are written by the superuser and the billing
# (evidence capability) only, and by Odoo's synchronisation (taxes, payment
# terms, rounding) after a change allowed by hand: an added line or a label.
# Non-serializable: an RPC caller cannot forge the grant through the context.
_DRAFT_SYNC_GRANT_KEY = "_wms_draft_sync_grant"
_DRAFT_SYNC_GRANT = object()
# The month-end drafts whose synchronisation is running, in this cursor: set
# while Odoo prepares and finalizes it, never while the change itself runs.
_DRAFT_SYNC_SCOPE_KEY = "wms_3pl_billing.draft_sync_scope"


def _with_draft_sync_grant(records, moves):
    return records.with_context(
        **{_DRAFT_SYNC_GRANT_KEY: (_DRAFT_SYNC_GRANT, frozenset(moves.ids))}
    )


def _draft_sync_grant(env):
    grant = env.context.get(_DRAFT_SYNC_GRANT_KEY)
    if isinstance(grant, tuple) and grant and grant[0] is _DRAFT_SYNC_GRANT:
        return grant[1]
    return frozenset()


@contextmanager
def _draft_sync_scope(env, move_ids):
    cache = env.cr.cache
    previous = cache.get(_DRAFT_SYNC_SCOPE_KEY, frozenset())
    cache[_DRAFT_SYNC_SCOPE_KEY] = move_ids
    try:
        yield
    finally:
        cache[_DRAFT_SYNC_SCOPE_KEY] = previous


@contextmanager
def _granted_sync(env, sync):
    """Run Odoo's synchronisation context manager ``sync`` with the granted
    month-end drafts open while it prepares and finalizes, not while the
    change it wraps runs."""
    move_ids = _draft_sync_grant(env)
    if not move_ids:
        with sync:
            yield
        return
    with _draft_sync_scope(env, move_ids):
        sync.__enter__()
    try:
        yield
    except BaseException as error:
        with _draft_sync_scope(env, move_ids):
            if not sync.__exit__(type(error), error, error.__traceback__):
                raise
    else:
        with _draft_sync_scope(env, move_ids):
            sync.__exit__(None, None, None)


# The 3PL invoices whose credit cap the operation running in this cursor may
# change, and the moves it touches: gathered by every guarded operation,
# checked once by the outermost one (``_credit_cap_guard``).
_CREDIT_CAP_SCOPE_KEY = "wms_3pl_billing.credit_cap_scope"


@contextmanager
def _credit_cap_guard(moves, structural=False):
    """Check the credit cap of every 3PL invoice the operation on ``moves``
    may change (``_wms_check_credit_within_invoice``): those above the moves
    before it runs, and those above them once it is done.

    Every path that changes what the cap reads goes through here: posting,
    reversal, reset, type switch, a move's write, create and deletion, and
    the creation, write and deletion of a line. A nested operation (a line
    written by its invoice, a posting within a reversal) only gathers its
    moves: the outermost checks them all when it ends, once Odoo's
    synchronisation of the lines is done, so that a base line changed before
    its tax line is never judged half way. In a savepoint when a 3PL invoice
    is involved from the start, or when the operation can bring one in
    (``structural``): a caller that catches the refusal, such as the batch
    reset to draft, keeps nothing of it."""
    env = moves.env
    cache = env.cr.cache
    before = moves._wms_capping_invoices()
    scope = cache.get(_CREDIT_CAP_SCOPE_KEY)
    if scope is not None:
        scope["invoices"].update(before.ids)
        scope["moves"].update(moves.ids)
        yield
        return
    scope = cache[_CREDIT_CAP_SCOPE_KEY] = {
        "invoices": set(before.ids),
        "moves": set(moves.ids),
    }
    try:
        # A customer invoice or credit note can become 3PL within the
        # operation (a contract line written on one of its lines): its
        # refusal must undo that too.
        customer = any(
            move.move_type in ("out_invoice", "out_refund") for move in moves.sudo()
        )
        if before or structural or customer:
            try:
                with env.cr.savepoint():
                    yield
                    _check_credit_cap_scope(env, scope)
            except Exception:
                # The cache still holds what the savepoint undid.
                env.invalidate_all()
                raise
        else:
            yield
            _check_credit_cap_scope(env, scope)
    finally:
        cache.pop(_CREDIT_CAP_SCOPE_KEY, None)


def _credit_cap_note(moves):
    """Add moves created by a guarded operation to what it checks."""
    scope = moves.env.cr.cache.get(_CREDIT_CAP_SCOPE_KEY)
    if scope is not None:
        scope["moves"].update(moves.ids)


def _check_credit_cap_scope(env, scope):
    # sudo: a credit note hidden from the caller still credits.
    Move = env["account.move"].sudo()
    moves = Move.browse(scope["moves"]).exists()
    invoices = Move.browse(scope["invoices"]).exists() | moves._wms_capping_invoices()
    invoices._wms_check_credit_within_invoice()
    # Whether an invoice is fully reversed reads its whole reversal tree
    # (``_wms_is_fully_reversed``), deeper than the key's depends reach:
    # recomputed here, in the savepoint, so that a period taken twice is
    # refused with the operation.
    env.add_to_compute(Move._fields["x_wms_active_contract_period_key"], invoices)
    invoices.flush_recordset(["x_wms_active_contract_period_key"])


# TASK-075 — les cinq codes d'articles de la facturation 3PL. Backés par les
# product.product de data/wms_billing_products.xml (Resolved Decisions :
# « les codes sont des produits, pas des chaînes de caractères ») ; cette
# Selection ne fait que classer la ligne, elle ne pilote jamais le produit
# facturé (qui reste contract_line.product_id, inchangé — FLOW-075).
WMS_BILLING_CODES = [
    ("STO", "STO — Entreposage"),
    ("STO-LW", "STO-LW — Entreposage (dernière semaine)"),
    ("HAND", "HAND — Manutention"),
    ("RISK", "RISK — Couverture des risques"),
    ("SERV", "SERV — Services accessoires"),
    # TASK-077 — sixième code, hors des cinq codes de base parce qu'il vise
    # autre chose : la couverture du risque portant sur le SURPLUS d'un
    # dépassement forfaitaire. Distinct de RISK (INV-116) — RISK se facture
    # une fois par palette à sa première entrée, RISK-OVR suit
    # l'épisode de dépassement et revient avec lui.
    ("RISK-OVR", "RISK-OVR — Couverture du risque sur dépassement"),
]

# qty_type (contract.line, voir contract_line.py) → code d'article. "wms_forfait"
# combine forfait d'entreposage + dépassement en une seule quantité
# (contract_line._qty_forfait, TASK-057) : ce calcul n'est pas touché par
# cette tâche (« lu, jamais réécrit »), donc la ligne qu'il produit reste
# unique et porte le code STO — rubrique A ou B selon
# _compute_wms_invoice_rubric ci-dessous, qui lit le montant sans jamais le
# modifier. "wms_service" est raccordé sans calcul (TASK-076).
_WMS_QTY_TYPE_TO_CODE = {
    "wms_storage": "STO",
    "wms_handling": "HAND",
    "wms_insurance": "RISK",
    "wms_forfait": "STO",
    "wms_service": "SERV",
    "wms_overrun_insurance": "RISK-OVR",
}

_LOCKED_MOVE_FINANCIAL_FIELDS = {
    "x_wms_contract_id",
    "x_wms_period_start",
    "x_wms_period_end",
    "company_id",
    "partner_id",
    "currency_id",
    "journal_id",
    "move_type",
    "name",
    "date",
    "ref",
    "invoice_date",
    "invoice_date_due",
    "invoice_payment_term_id",
    "invoice_cash_rounding_id",
    "fiscal_position_id",
    "payment_reference",
    "state",
    "x_wms_validation_state",
    "invoice_line_ids",
    "line_ids",
}

# What the credit cap reads of a line, or what Odoo computes it from: frozen
# once its move of a 3PL reversal tree is posted (``_wms_in_3pl_tree``).
_POSTED_AMOUNT_FIELDS = {
    "quantity",
    "price_unit",
    "discount",
    "tax_ids",
    "balance",
    "amount_currency",
    "debit",
    "credit",
    "currency_id",
    "company_id",
    "company_currency_id",
    # The type of a line decides whether its invoice counts it as base, as
    # tax or not at all (``_compute_amount``, ``_wms_counted_tax_lines``).
    "display_type",
    "is_storno",
    # What the entry books, and the repartition lines the per-tax-part cap
    # reads its tax lines by.
    "account_id",
    "tax_repartition_line_id",
    "tax_line_id",
    "group_tax_id",
    "tax_base_amount",
    "extra_tax_data",
    "price_subtotal",
    "price_total",
    "move_id",
    # Odoo recomputes the price from the product and its unit, posted or not.
    "product_id",
    "product_uom_id",
}

# What the credit cap reads of a move itself: its type, its place in the
# reversal tree, and what converts its amounts. Frozen once a move of a 3PL
# reversal tree is posted; ``state`` is guarded on its own.
_POSTED_TREE_MOVE_FIELDS = {
    "move_type",
    "reversed_entry_id",
    "currency_id",
    "company_id",
    "date",
    "invoice_date",
    # Stored totals the cap reads: an ORM write stores them as given.
    "amount_untaxed",
    "amount_tax",
    "amount_total",
    "amount_untaxed_signed",
    "amount_tax_signed",
    "amount_total_signed",
    # Lifting it would take the tree out of the cap, for the superuser too.
    "x_wms_needs_approval",
}

_WMS_IDENTITY_FIELDS = {
    "x_wms_contract_id",
    "x_wms_period_start",
    "x_wms_period_end",
    "x_wms_validation_state",
    "move_type",
    "company_id",
    "partner_id",
    "currency_id",
    "journal_id",
    "invoice_payment_term_id",
    "invoice_date",
}

_LOCKED_LINE_FINANCIAL_FIELDS = {
    "name",
    "sequence",
    "date",
    "invoice_date",
    "ref",
    "is_storno",
    "display_type",
    "quantity",
    "price_unit",
    "discount",
    "product_id",
    "product_uom_id",
    "account_id",
    "tax_ids",
    "group_tax_id",
    "tax_line_id",
    "tax_repartition_line_id",
    "tax_tag_ids",
    "tax_base_amount",
    "extra_tax_data",
    "contract_line_id",
    "wms_origin_month",
    "balance",
    "amount_currency",
    "debit",
    "credit",
    "currency_id",
    "partner_id",
    "date_maturity",
    "analytic_distribution",
    "deductible_amount",
    "discount_date",
    "discount_amount_currency",
    "discount_balance",
    "price_subtotal",
    "price_total",
    "move_id",
}

# What sets the billed total of a month-end draft from the invoice itself.
_DRAFT_BILLING_MOVE_LOCKED_FIELDS = {
    "fiscal_position_id",
    "invoice_cash_rounding_id",
    # Its inverse rewrites the tax lines, which carry no contract line.
    "tax_totals",
}

# The lines a user may add by hand to a month-end draft, through the invoice
# as directly: they bill something else, they do not rewrite its amounts.
_HAND_ADDED_LINE_TYPES = {"product", "line_section", "line_subsection", "line_note"}

# What a line added by hand never carries, nor gets from a context default:
# Odoo computes its amounts and its taxes. The ``wms_*`` fields (contract
# links, regularisation, evidence) are refused as well.
_HAND_ADDED_LINE_FORBIDDEN_FIELDS = {
    "contract_line_id",
    "tax_line_id",
    "tax_repartition_line_id",
    "tax_base_amount",
    "tax_tag_ids",
    "tax_tag_invert",
    "group_tax_id",
    "extra_tax_data",
    "balance",
    "amount_currency",
    "debit",
    "credit",
    "amount_residual",
    "amount_residual_currency",
    "price_subtotal",
    "price_total",
    "is_storno",
    "date_maturity",
    "discount_date",
    "discount_amount_currency",
    "discount_balance",
}

# What a user may still change by hand on a line of a month-end draft: its
# label (``label`` is what the invoice form edits; its inverse writes
# ``name``), and the real surplus value the customer declares (restricted to
# the Resp. Admin, it changes no amount: only the regularisation action bills
# it). None needs Odoo to resynchronise the invoice.
_DRAFT_LINE_EDITABLE_FIELDS = {"name", "label", "wms_surplus_real_value"}

# Non-serializable: an RPC caller cannot forge it through the context. Held
# only by account.move.unlink, which deletes the whole invoice.
_MOVE_UNLINK_TOKEN = object()


class AccountMove(models.Model):
    """Extend account.move with 3PL validation state and DG gate on posting."""

    _inherit = "account.move"

    _wms_unique_active_contract_period = models.Constraint(
        "UNIQUE(x_wms_active_contract_period_key)",
        "Only one non-cancelled 3PL invoice is allowed per contract and period.",
    )

    x_wms_validation_state = fields.Selection(
        selection=[
            ("draft", "Billing Draft"),
            ("validated", "Validated (resp. admin)"),
            ("invoiced", "Invoiced (DG confirmed)"),
        ],
        string="3PL Invoice State",
        default="draft",
        copy=False,
        tracking=True,
        help=(
            "Controls the approval workflow for 3PL invoices. "
            "The DG confirmation posts the invoice."
        ),
    )

    x_wms_contract_id = fields.Many2one(
        "contract.contract",
        string="Source Contract",
        ondelete="set null",
        copy=False,
        help="The recurring contract that generated this invoice.",
    )

    x_wms_period_start = fields.Date(
        string="Billing Period Start",
        copy=False,
    )

    x_wms_period_end = fields.Date(
        string="Billing Period End",
        copy=False,
    )
    # Set by the month-end billing on the cancelled invoices of a month it
    # processed again, replacement or not: such an invoice no longer leaves
    # its month to redo (contract._wms_cancelled_processed_months). Written by
    # the billing alone, as hiding a month from the month-end skips its billing.
    x_wms_month_redone = fields.Boolean(
        string="Month Redone by Month-End",
        readonly=True,
        copy=False,
    )
    # Stored and sticky: computed once (install, upgrade, creation), then only
    # ever raised by _wms_mark_needs_approval, never lowered but by the
    # superuser. Recomputed from the lines, it would fall back to False as soon
    # as a line, its contract line or its type changed.
    x_wms_needs_approval = fields.Boolean(
        string="Needs 3PL Approval",
        compute="_compute_wms_needs_approval",
        store=True,
        copy=False,
        help="A 3PL invoice: posted only by the DG confirmation.",
    )
    x_wms_active_contract_period_key = fields.Char(
        compute="_compute_wms_active_contract_period_key",
        store=True,
        index=True,
        copy=False,
    )

    # No @api.depends, deliberately: see the field.
    def _compute_wms_needs_approval(self):
        for move in self:
            move.x_wms_needs_approval = move._wms_has_approval_marker()

    def _wms_has_approval_marker(self):
        """The 3PL identity, an approval under way, a surplus regularisation,
        or a line billing a ``wms_*`` contract line: the contract's own
        invoicing (OCA) produced such moves without identity before it refused
        3PL contracts. A regularisation invoice or credit note has no 3PL
        identity either, and waits for the same approval."""
        self.ensure_one()
        # sudo: who posts does not necessarily read the contracts.
        lines = self.sudo().invoice_line_ids
        return bool(
            self.x_wms_contract_id
            or self.x_wms_validation_state != "draft"
            or lines.wms_regularisation_origin_id
            or set(lines.contract_line_id.mapped("qty_type")) & WMS_QTY_TYPE_KEYS
        )

    def _wms_mark_needs_approval(self):
        """Raise the flag of the moves that now carry a 3PL marker."""
        to_mark = self.sudo().filtered(
            lambda move: not move.x_wms_needs_approval
            and move._wms_has_approval_marker()
        )
        if to_mark:
            to_mark.write({"x_wms_needs_approval": True})

    @api.depends(
        "move_type",
        "state",
        "x_wms_contract_id",
        "x_wms_period_start",
        "x_wms_period_end",
        "amount_total",
        "reversal_move_ids.state",
        "reversal_move_ids.amount_total",
        # The reversal of a credit note gives the period back to the invoice.
        "reversal_move_ids.reversal_move_ids.state",
        "reversal_move_ids.reversal_move_ids.amount_total",
    )
    def _compute_wms_active_contract_period_key(self):
        # A fully reversed invoice leaves its period to one replacement.
        for move in self:
            if (
                move.move_type == "out_invoice"
                and move.state != "cancel"
                and move.x_wms_contract_id
                and move.x_wms_period_start
                and move.x_wms_period_end
                and not move._wms_is_fully_reversed()
            ):
                move.x_wms_active_contract_period_key = "%s:%s:%s" % (
                    move.x_wms_contract_id.id,
                    move.x_wms_period_start,
                    move.x_wms_period_end,
                )
            else:
                move.x_wms_active_contract_period_key = False

    @api.depends("move_type", "x_wms_needs_approval", "reversed_entry_id")
    # pylint: disable-next=missing-return  # a compute returns nothing
    def _compute_show_reset_to_draft_button(self):
        """Hidden on a posted move of a 3PL reversal tree that the server
        refuses to reset (``_wms_check_3pl_tree_kept``), invoice or credit
        note: the button would only raise. The refusal stays the guard."""
        super()._compute_show_reset_to_draft_button()
        refused = self._wms_posted_3pl_tree_moves().filtered(
            lambda move: not move._wms_may_reset_posted_3pl_entry()
        )
        for move in self:
            if move in refused:
                move.show_reset_to_draft_button = False

    def _wms_is_fully_reversed(self):
        """Posted credit notes reverse this invoice for its whole total, net
        of their own reversals (``_wms_posted_credits``)."""
        self.ensure_one()
        if not self.id:
            return False
        refunds = self._wms_posted_credits()
        if not refunds:
            return False
        currency = self.currency_id
        credited = sum(
            (1 if refund.move_type == "out_refund" else -1)
            * refund.currency_id._convert(
                refund.amount_total,
                currency,
                self.company_id,
                refund.invoice_date or refund.date,
            )
            for refund in refunds
        )
        return currency.compare_amounts(credited, self.amount_total) >= 0

    @api.model
    def _wms_live_period_invoices(self, vals):
        """The non-cancelled 3PL invoices of the identity in ``vals``."""
        return self.sudo().search(
            [
                ("move_type", "=", "out_invoice"),
                ("state", "!=", "cancel"),
                ("x_wms_contract_id", "=", vals["x_wms_contract_id"]),
                ("x_wms_period_start", "=", vals["x_wms_period_start"]),
                ("x_wms_period_end", "=", vals["x_wms_period_end"]),
            ]
        )

    @api.model
    def _wms_is_replacement_values(self, vals):
        """A draft invoice for a 3PL period whose every live invoice is fully
        reversed: the replacement of "Reverse and create invoice"."""
        if not (
            vals.get("move_type") == "out_invoice"
            and vals.get("x_wms_contract_id")
            and vals.get("x_wms_period_start")
            and vals.get("x_wms_period_end")
            and vals.get("x_wms_validation_state", "draft") == "draft"
        ):
            return False
        existing = self._wms_live_period_invoices(vals)
        return bool(existing) and all(
            move._wms_is_fully_reversed() for move in existing
        )

    @api.model_create_multi
    def create(self, vals_list):
        identity_fields = ("x_wms_contract_id", "x_wms_period_start", "x_wms_period_end")
        # No invoice is born redone, whatever its values or a context default
        # say: the month-end billing marks a cancelled invoice, by write.
        vals_list = [{**vals, "x_wms_month_redone": False} for vals in vals_list]
        replacements = [
            index
            for index, vals in enumerate(vals_list)
            if self._wms_is_replacement_values(vals)
        ]
        forged = any(
            index not in replacements
            and (
                any(vals.get(field_name) for field_name in identity_fields)
                or vals.get("x_wms_validation_state", "draft") != "draft"
            )
            for index, vals in enumerate(vals_list)
        )
        if forged and not has_evidence_write_capability(self):
            raise UserError(_("3PL invoice identity cannot be forged directly."))
        for index, vals in enumerate(vals_list):
            if any(vals.get(field_name) for field_name in identity_fields):
                # A replacement is copied from its invoice: its lines are
                # checked once created.
                self._wms_validate_billing_identity_values(
                    vals,
                    require_line_values=index not in replacements,
                    billed_terms=(
                        {
                            move.invoice_payment_term_id.id
                            for move in self._wms_live_period_invoices(vals)
                        }
                        if index in replacements
                        else None
                    ),
                )
            if index in replacements:
                # The reversed invoice leaves its period key before the
                # replacement takes it, even if that key predates the rule.
                existing = self._wms_live_period_invoices(vals)
                self.env.add_to_compute(
                    self._fields["x_wms_active_contract_period_key"], existing
                )
                existing.flush_recordset(["x_wms_active_contract_period_key"])
            elif (
                vals.get("move_type") == "out_invoice"
                and all(vals.get(field_name) for field_name in identity_fields)
                and self._wms_live_period_invoices(vals)
            ):
                raise ValidationError(
                    _(
                        "Only one non-cancelled 3PL invoice is allowed per "
                        "contract and period."
                    )
                )
        # A move created under another one, or a 3PL invoice, enters the
        # credit cap of the 3PL invoices above it.
        linked = any(vals.get("reversed_entry_id") for vals in vals_list)
        with _credit_cap_guard(self.browse(), structural=linked):
            moves = super().create(vals_list)
            _credit_cap_note(moves)
            for index in replacements:
                move = moves[index]
                move._wms_validate_canonical_billing_move(
                    move.x_wms_contract_id,
                    move.x_wms_period_start,
                    move.x_wms_period_end,
                )
            moves._wms_mark_needs_approval()
        return moves

    def copy_data(self, default=None):
        """"Reverse and create invoice" copies a 3PL invoice with its identity.

        The copy is the replacement of a fully reversed invoice: it keeps its
        contract and period, so it stays one 3PL invoice of that period, gated
        by the Resp. Admin and DG approval. The evidence (frozen basis, risk
        coverage, services) stays linked to the reversed invoice, which the
        replacement shares its period with. A plain duplicate, or the credit
        note itself, gets no identity.
        """
        vals_list = super().copy_data(default)
        if not self.env.context.get("include_business_fields") or (
            default or {}
        ).get("reversed_entry_id"):
            return vals_list
        for move, vals in zip(self, vals_list):
            if move.move_type == "out_invoice" and move.x_wms_contract_id:
                vals.update(
                    {
                        "x_wms_contract_id": move.x_wms_contract_id.id,
                        "x_wms_period_start": move.x_wms_period_start,
                        "x_wms_period_end": move.x_wms_period_end,
                        "invoice_date": move.invoice_date,
                        "invoice_payment_term_id": move.invoice_payment_term_id.id,
                    }
                )
        return vals_list

    def _reverse_moves(self, default_values_list=None, cancel=False):
        """"Reverse and create invoice" on an approved 3PL invoice.

        Its full credit note is posted at once by Odoo: it carries the DG
        approval of the invoice it cancels, so only the DG may do it. A plain
        credit note (``cancel`` false) stays a draft that goes through the
        approval, and nothing bills it again. After a partial credit note, the
        full credit note credits only what remains (``_wms_net_prior_credits``).
        The credit cap is checked once the reversal is complete, its lines
        settled and, for a full credit note, posted (``_credit_cap_guard``).
        """
        with _credit_cap_guard(self, structural=True):
            reverse_moves = self._wms_reverse_moves(default_values_list, cancel)
            _credit_cap_note(reverse_moves)
            return reverse_moves

    def _wms_check_dg_replaces(self):
        """Only the DG reverses and replaces a gated 3PL invoice."""
        gated = self.filtered(
            lambda move: move.move_type == "out_invoice" and move.x_wms_needs_approval
        )
        if gated and not self.env.su and not self.env.user.has_group("wms_3pl_billing.group_dg"):
            raise UserError(
                _("Only users in the Billing DG group can reverse and replace a 3PL invoice.")
            )

    def _wms_reverse_moves(self, default_values_list, cancel):
        """The reversal itself, which ``_reverse_moves`` runs in the cap's guard."""
        gated = self.filtered(
            lambda move: move.move_type == "out_invoice" and move.x_wms_needs_approval
        )
        if not cancel or not gated:
            return super()._reverse_moves(default_values_list, cancel=cancel)
        gated._wms_check_dg_replaces()
        default_values_list = default_values_list or [{} for _move in self]
        for move, default_values in zip(self, default_values_list):
            if move in gated:
                default_values["x_wms_validation_state"] = "invoiced"
        reverse_moves = super(
            AccountMove,
            with_prior_credit_netting_capability(with_evidence_write_capability(self)),
        )._reverse_moves(default_values_list, cancel=cancel)
        # Never leak the non-serializable capabilities on the returned recordset.
        reverse_moves = reverse_moves.with_env(self.env)
        reverse_moves._wms_reconcile_prior_credits()
        return reverse_moves

    def _post(self, soft=True):
        # The whole posting, its write of the state and what Odoo does after.
        with _credit_cap_guard(self, structural=True):
            if has_prior_credit_netting_capability(self):
                self._wms_net_prior_credits()
            return super()._post(soft)

    def _wms_net_prior_credits(self):
        """The full credit note of "Reverse and create invoice" credits only
        what the posted credit notes of its invoice left, net of their own
        reversals (``_wms_posted_credits``).

        Each line of those credit notes comes back on it with the opposite
        quantity, each line of their reversals with its own: with them, the
        credit notes of the invoice add up to its total, line by line, and the
        cap holds. A line of another currency or
        tax mode comes back at its amount. What rounding leaves between the
        reversal and what remains is settled apart for the untaxed base and
        for each tax part (``_wms_settle_rounding``); beyond it, the reversal
        is refused.
        """
        reversals = self.filtered(
            lambda move: move.state == "draft" and move._wms_credits_a_3pl_invoice()
        )
        for reversal in reversals:
            invoice = reversal.reversed_entry_id
            prior = invoice._wms_posted_credits() - reversal
            if not prior:
                continue
            currency = reversal.currency_id
            lines = prior.invoice_line_ids.filtered(
                lambda line: line.display_type == "product"
            )
            commands = []
            converted = []
            for line in lines:
                # A credit note's line comes back with the opposite quantity;
                # a line of the reversal of a credit note, with its own.
                sign = -1 if line.move_id.move_type == "out_refund" else 1
                vals = line.with_context(include_business_fields=True).copy_data(
                    {"quantity": sign * line.quantity}
                )[0]
                # The line takes the reversal's currency: copied, a line of
                # another currency would keep it, its tax on a line apart.
                for field_name in ("move_id", "balance", "amount_currency", "currency_id"):
                    vals.pop(field_name, None)
                if (
                    line.currency_id != currency
                    or line.move_id.document_tax_mode != reversal.document_tax_mode
                ):
                    # Its unit price would not read the same on the reversal:
                    # the line comes back at its amount in the reversal's
                    # mode, rounded to the cent. A fraction of a cent would be
                    # re-rounded by Odoo with the other lines of its sign
                    # (``_round_tax_details_base_lines``, base and tax
                    # together when its tax rounds to zero), moving a cent
                    # between base and tax that no settlement could follow.
                    amount = (
                        line.price_total
                        if reversal.document_tax_mode == "tax_included"
                        else line.price_subtotal
                    )
                    vals.update(
                        quantity=-1.0,
                        discount=0.0,
                        price_unit=line.currency_id._convert(
                            -sign * amount,
                            currency,
                            reversal.company_id,
                            line.move_id.invoice_date or line.move_id.date,
                        ),
                    )
                    converted.append(len(commands))
                commands.append(Command.create(vals))
            before = reversal.invoice_line_ids
            reversal.write({"invoice_line_ids": commands})
            created = (reversal.invoice_line_ids - before).sorted("id")
            # What remains, part by part and in total, as the cap counts it.
            left = invoice._wms_credit_parts_left(prior, currency)
            if currency.compare_amounts(sum(left.values()), 0.0) <= 0:
                raise UserError(
                    _(
                        "Invoice %(invoice)s is already fully credited: there is "
                        "nothing left to reverse.",
                        invoice=invoice.display_name,
                    )
                )
            # Each document rounds its taxes on its own, globally rounded:
            # up to one unit per tax and document; and one per converted line.
            taxes = (reversal | prior).invoice_line_ids.tax_ids
            tolerance = currency.rounding * (
                max(len(taxes), 1) * (len(prior) + 1) + len(converted)
            )
            converted_lines = created.browse(
                [created[index].id for index in converted]
                if len(created) == len(commands)
                else []
            )
            reversal._wms_settle_rounding(left, converted_lines, tolerance)

    def _wms_credit_parts(self, currency):
        """What this invoice charges, or this credit note credits, in
        ``currency``: its untaxed amount under the key ``False``, and its tax
        by invoice repartition line (``_wms_tax_part``). Only the tax lines
        that count in the document's totals: Odoo leaves a cost of goods sold
        line out of them (``_compute_amount``), whatever it carries.

        Each part is converted and rounded on its own, as Odoo converts each
        line of the move: the parts add up to the document's total in its own
        currency, and the cap counts a credit note in another currency as the
        sum of its converted parts. That sum may differ by a rounding unit per
        part from its total converted at once; the per-part and total checks
        read the same figure, so the closing reversal of a partly credited
        invoice is never refused for that difference."""
        self.ensure_one()
        parts = {False: self.amount_untaxed}
        for line in self._wms_counted_tax_lines():
            key = self._wms_tax_part(line)
            parts[key] = parts.get(key, 0.0) + self.direction_sign * line.amount_currency
        return {
            key: self.currency_id._convert(
                amount, currency, self.company_id, self.invoice_date or self.date
            )
            for key, amount in parts.items()
        }

    def _wms_counted_tax_lines(self):
        """The tax lines of this move that its totals count."""
        return self.line_ids.filtered(
            lambda line: line.tax_repartition_line_id and line.display_type != "cogs"
        )

    @api.model
    def _wms_tax_part(self, line):
        """The part a tax line counts under: the invoice repartition line of
        its tax at the place of its own. Odoo pairs a tax's invoice and refund
        distributions by order (``_validate_repartition_lines``), and a tax
        may book its refunds on another account than its invoices: the tax of
        a credit note counts against the tax its invoice charged there."""
        repartition = line.tax_repartition_line_id
        if repartition.document_type == "invoice":
            return repartition
        tax = repartition.tax_id

        def order(rep):
            return (rep.sequence, rep.id)

        position = tax.refund_repartition_line_ids.sorted(order).ids.index(repartition.id)
        return tax.invoice_repartition_line_ids.sorted(order)[position]

    def _wms_credit_parts_left(self, refunds, currency):
        """What the credit notes ``refunds`` leave of this invoice, by part
        (``_wms_credit_parts``), in ``currency``. An invoice among them, the
        reversal of one of those credit notes, gives back what it charges."""
        self.ensure_one()
        left = self._wms_credit_parts(currency)
        for refund in refunds:
            sign = -1 if refund.move_type == "out_refund" else 1
            for key, amount in refund._wms_credit_parts(currency).items():
                left[key] = left.get(key, 0.0) + sign * amount
        return {key: currency.round(amount) for key, amount in left.items()}

    @api.model
    def _wms_part_overcredited(self, charged, left, currency):
        """Whether credit notes leaving ``left`` of a part that charged
        ``charged`` credit more than it: past zero, on the sign of what it
        charged, as a tax distributed at minus 100 percent charges a negative
        part (``_validate_repartition_lines``); any credit at all on a part it
        never charged, such as a tax it did not apply."""
        sign = currency.compare_amounts(charged, 0.0)
        if not sign:
            return not currency.is_zero(left)
        return sign * currency.compare_amounts(left, 0.0) < 0

    @api.model
    def _wms_credit_part_label(self, key):
        return key.tax_id.display_name if key else _("the untaxed amount")

    def _wms_settle_rounding(self, remaining, converted_lines, tolerance):
        """Bring the reversal to ``remaining``, part by part, when only
        rounding, within ``tolerance``, parts them.

        A base gap only comes from a conversion: a line copied in the same
        currency and tax mode credits back exactly what its credit note
        credited, rounded the same way, while a converted line comes back at
        its own amount rounded to the cent, and its credit note counts at its
        base converted as a whole. So the base is settled, in whole cents, on
        the last converted line, the only base line whose amount is itself a
        rounding, tax excluded or included (``_wms_settle_base_rounding``);
        a tax line cannot hold
        it, as a base cent would then be booked as tax. The tax of that line
        moves with its price, by a fraction of a cent, and is settled with the
        other tax just after. The tax of a part is settled on its single tax
        line: its amount written alone, Odoo keeps it (``_sync_tax_lines``
        recomputes the taxes only when a base line changes), so this comes
        after every base line change. Anything else refuses the reversal.
        """
        self.ensure_one()
        currency = self.currency_id
        invoice = self.reversed_entry_id
        charged = invoice._wms_credit_parts(currency)
        negative = [
            key
            for key, amount in remaining.items()
            if self._wms_part_overcredited(charged.get(key, 0.0), amount, currency)
        ]
        if negative:
            raise UserError(
                _(
                    "The credit notes of invoice %(invoice)s already credit more "
                    "than it charged on %(part)s: it cannot be reversed.",
                    invoice=invoice.display_name,
                    part=self._wms_credit_part_label(negative[0]),
                )
            )
        self._wms_settle_base_rounding(remaining[False], converted_lines, tolerance)
        self._wms_settle_tax_rounding(remaining, tolerance)
        credited = self._wms_credit_parts(currency)
        for key in set(remaining) | set(credited):
            amount, left = credited.get(key, 0.0), remaining.get(key, 0.0)
            if currency.compare_amounts(amount, left):
                raise UserError(
                    _(
                        "The reversal of invoice %(invoice)s would credit "
                        "%(credited)s on %(part)s, not the %(remaining)s that its "
                        "credit notes leave.",
                        invoice=invoice.display_name,
                        part=self._wms_credit_part_label(key),
                        credited=currency.format(amount),
                        remaining=currency.format(left),
                    )
                )

    def _wms_settle_base_rounding(self, base, converted_lines, tolerance):
        """Move the unit price of the last converted line until the reversal's
        untaxed amount is ``base``, within ``tolerance``.

        Quantity -1: the line credits minus its unit price. Tax excluded, its
        price is its base, so one move settles it. Tax included, its price
        also carries its tax: a cent of price moves the base by one cent or
        none, never more, so the base reaches ``base`` in a few moves, never
        past it. Whatever is still off is refused by the final comparison.
        The moves are bounded in count and in total, whatever their sign: a
        tax whose base does not follow the price (negative percentage) could
        otherwise swing the base back and forth for ever.
        """
        currency = self.currency_id
        gap = currency.round(base - self.amount_untaxed)
        if currency.is_zero(gap) or abs(gap) > tolerance:
            return
        line = converted_lines[-1:]
        if not line:
            self._wms_raise_unsettled_rounding(False)
        moved = 0.0
        for _attempt in range(4):
            if currency.is_zero(gap) or moved + abs(gap) > tolerance * 2:
                break
            moved += abs(gap)
            self.write(
                {
                    "invoice_line_ids": [
                        Command.update(line.id, {"price_unit": line.price_unit - gap})
                    ]
                }
            )
            gap = currency.round(base - self.amount_untaxed)

    def _wms_settle_tax_rounding(self, remaining, tolerance):
        """Write on the tax line of each part what rounding keeps it from the
        tax that remains there; the company amount follows at the rate of the
        reversal."""
        currency = self.currency_id
        credited = self._wms_credit_parts(currency)
        commands = []
        for key in (set(remaining) | set(credited)) - {False}:
            gap = currency.round(remaining.get(key, 0.0) - credited.get(key, 0.0))
            if currency.is_zero(gap) or abs(gap) > tolerance:
                # Beyond the tolerance, the final comparison refuses it.
                continue
            line = self._wms_counted_tax_lines().filtered(
                lambda tax_line, part=key: self._wms_tax_part(tax_line) == part
            )
            if len(line) != 1:
                self._wms_raise_unsettled_rounding(key)
            amount_currency = line.amount_currency + self.direction_sign * gap
            if line.currency_id == line.company_currency_id:
                balance = amount_currency
            else:
                balance = line.company_currency_id.round(
                    amount_currency / self.invoice_currency_rate
                )
            commands.append(
                Command.update(
                    line.id, {"amount_currency": amount_currency, "balance": balance}
                )
            )
        if commands:
            self.write({"line_ids": commands})

    def _wms_raise_unsettled_rounding(self, key):
        raise UserError(
            _(
                "The rounding left by the reversal of invoice %(invoice)s on "
                "%(part)s does not fall on a single line: it cannot be reversed.",
                invoice=self.reversed_entry_id.display_name,
                part=self._wms_credit_part_label(key),
            )
        )

    def _wms_reconcile_prior_credits(self):
        """Settle the reversed invoice with its earlier credit notes too.

        Posting the reversal unreconciles the invoice before matching it with
        the reversal alone (``_post``, ``move_reverse_cancel``): the earlier
        credit notes would stay open, and the invoice with them.
        """
        for reversal in self.filtered(lambda move: move._wms_credits_a_3pl_invoice()):
            invoice = reversal.reversed_entry_id
            prior = invoice._wms_posted_credits() - reversal
            lines = (invoice | prior.with_env(self.env)).line_ids.filtered(
                lambda line: line.account_id.account_type == "asset_receivable"
                and not line.reconciled
            )
            for group in lines.grouped("account_id").values():
                if len(group.move_id) > 1:
                    group.reconcile()

    def _wms_posted_credits(self):
        """The posted credit notes of this invoice, readable or not, with the
        posted reversals of those credit notes, and so on: a credit note
        cancelled by its own reversal credits nothing
        (``_wms_credit_parts_left``). The reversals are followed whatever
        their state: a posted credit note still credits under a reversal
        reset to draft. Every move linked under the invoice is followed,
        whatever its type at whatever depth: a credit note linked to a credit
        note, or to a debit of the invoice, credits it too; only an invoice
        reversing a credit note gives back."""
        self.ensure_one()
        # sudo: a credit note hidden from the reader still credits.
        tree = level = self.sudo()
        while level:
            level = self.sudo().search([("reversed_entry_id", "in", level.ids)]) - tree
            tree |= level
        return (tree - self.sudo()).filtered(
            lambda move: move.state == "posted"
            and (
                move.move_type == "out_refund"
                or (
                    move.move_type == "out_invoice"
                    and move.reversed_entry_id.move_type == "out_refund"
                )
            )
        )

    @api.model
    def _wms_billing_identity_contract(self, vals):
        identity = {
            field_name: vals.get(field_name)
            for field_name in (
                "x_wms_contract_id",
                "x_wms_period_start",
                "x_wms_period_end",
            )
        }
        if not all(identity.values()):
            raise UserError(
                _("A 3PL invoice requires a complete contract and period identity.")
            )
        contract = (
            self.env["contract.contract"].browse(identity["x_wms_contract_id"]).exists()
        )
        if not contract:
            raise UserError(_("The 3PL source contract does not exist."))
        return identity, contract

    @api.model
    def _wms_expected_billing_identity(self, contract, period_end):
        expected = {
            "move_type": "out_invoice",
            "company_id": contract.company_id.id,
            "partner_id": contract.partner_id.id,
            "currency_id": contract.currency_id.id,
            "invoice_date": period_end,
        }
        if contract.journal_id:
            expected["journal_id"] = contract.journal_id.id
        expected["invoice_payment_term_id"] = contract._wms_billing_payment_term().id
        return expected

    @api.model
    def _wms_validate_expected_billing_identity(self, vals, contract, expected):
        labels = {
            "move_type": _("type"),
            "company_id": _("company"),
            "partner_id": _("partner"),
            "currency_id": _("currency"),
            "journal_id": _("journal"),
            "invoice_payment_term_id": _("payment term"),
            "invoice_date": _("invoice date"),
        }
        for field_name, expected_value in expected.items():
            if vals.get(field_name) != expected_value:
                raise UserError(
                    _(
                        "The 3PL invoice %(field)s must match source contract "
                        "'%(contract)s'.",
                        field=labels[field_name],
                        contract=contract.display_name,
                    )
                )

    @api.model
    def _wms_validate_billing_line_values(self, vals, contract, required):
        invoice_line_commands = vals.get("invoice_line_ids") or []
        created_line_values = [
            command[2]
            for command in invoice_line_commands
            if command and command[0] == 0
        ]
        if required and (
            not created_line_values
            or any(
                not line_values.get("contract_line_id")
                or self.env["contract.line"]
                .browse(line_values["contract_line_id"])
                .contract_id
                != contract
                for line_values in created_line_values
            )
        ):
            raise UserError(
                _(
                    "A 3PL invoice requires contract-generated invoice lines "
                    "belonging to its source contract."
                )
            )

    @api.model
    def _wms_validate_billing_identity_values(
        self, vals, require_line_values=True, billed_terms=None
    ):
        """``billed_terms``: the payment terms (ids, ``False`` for none) of an
        invoice already billed — its own, or those of the invoice a replacement
        replaces. Such an invoice keeps its term; only a new one takes the term
        the contract bills today."""
        identity, contract = self._wms_billing_identity_contract(vals)
        expected = self._wms_expected_billing_identity(
            contract, identity["x_wms_period_end"]
        )
        if billed_terms is not None:
            term = vals.get("invoice_payment_term_id")
            # Outside the billed terms, any of them: the check below refuses.
            expected["invoice_payment_term_id"] = (
                term if term in billed_terms else next(iter(billed_terms))
            )
        self._wms_validate_expected_billing_identity(vals, contract, expected)
        if identity["x_wms_period_start"] > identity["x_wms_period_end"]:
            raise UserError(_("The 3PL billing period start must not exceed its end."))
        self._wms_validate_billing_line_values(vals, contract, require_line_values)
        return contract

    def _wms_validate_canonical_invoice_lines(self, contract, required):
        invalid_lines = self.invoice_line_ids.filtered(
            lambda line: (
                not line.contract_line_id
                or line.contract_line_id.contract_id != contract
            )
        )
        if required and (not self.invoice_line_ids or invalid_lines):
            raise UserError(
                _(
                    "The existing 3PL invoice does not have the expected "
                    "contract-generated invoice-line shape."
                )
            )

    def _wms_validate_canonical_billing_move(
        self, contract, period_start, period_end, require_lines=True
    ):
        self.ensure_one()
        expected_values = {
            "move_type": self.move_type,
            "company_id": self.company_id.id,
            "partner_id": self.partner_id.id,
            "currency_id": self.currency_id.id,
            "journal_id": self.journal_id.id,
            "invoice_payment_term_id": self.invoice_payment_term_id.id,
            "invoice_date": self.invoice_date,
            "x_wms_contract_id": self.x_wms_contract_id.id,
            "x_wms_period_start": self.x_wms_period_start,
            "x_wms_period_end": self.x_wms_period_end,
        }
        self._wms_validate_billing_identity_values(
            expected_values,
            require_line_values=False,
            billed_terms={self.invoice_payment_term_id.id},
        )
        if not contract.journal_id and (
            self.journal_id.company_id != contract.company_id
            or self.journal_id.type != "sale"
        ):
            raise UserError(
                _(
                    "The 3PL invoice journal must be a sales journal of the contract company."
                )
            )
        if self.state == "posted" and self.x_wms_validation_state != "invoiced":
            raise UserError(
                _("A posted 3PL invoice must have completed the 3PL approval workflow.")
            )
        if (
            self.x_wms_contract_id != contract
            or self.x_wms_period_start != period_start
            or self.x_wms_period_end != period_end
        ):
            raise UserError(
                _("The existing 3PL invoice has a different source identity.")
            )
        self._wms_validate_canonical_invoice_lines(contract, require_lines)
        return True

    # ── Validation actions ─────────────────────────────────────────────────

    def action_wms_invoice_validate(self):
        """Resp. Admin validates the invoice billing data."""
        for move in self:
            if not self.env.user.has_group("wms_3pl_billing.group_resp_admin"):
                raise UserError(
                    _(
                        "Only users in the Billing Admin group can validate invoices."
                    )
                )
            if move.x_wms_validation_state != "draft":
                raise UserError(
                    _("Invoice is already in state '%s'.", move._wms_validation_state_label())
                )
            move._wms_check_billing_currency()
            with_evidence_write_capability(move).write(
                {"x_wms_validation_state": "validated"}
            )

    def action_wms_invoice_confirm(self):
        """DG confirms the validated invoices and posts them, in one step.

        The approval and the posting stand or fall together: if posting fails
        (archived account, analytic or any other accounting check), the
        savepoint rolls the approval back and the invoice stays validated.
        """
        for move in self:
            if not self.env.user.has_group("wms_3pl_billing.group_dg"):
                raise UserError(
                    _("Only users in the Billing DG group can confirm invoices.")
                )
            if move.x_wms_validation_state != "validated":
                raise UserError(
                    _(
                        "Invoice must be validated by Resp. Admin before DG can confirm. "
                        "Current state: %s",
                        move._wms_validation_state_label(),
                    )
                )
            move._wms_check_billing_currency()
        with self.env.cr.savepoint():
            with_evidence_write_capability(self).write(
                {"x_wms_validation_state": "invoiced"}
            )
            # The checks of the native Confirm button, except the abnormal
            # amount wizard: the DG's confirmation is that review, and a wizard
            # returned here would leave an approved invoice unposted.
            self.with_context(
                validate_analytic=True, disable_abnormal_invoice_detection=True
            ).action_post()

    def _wms_validation_state_label(self):
        """The 3PL billing state as the user reads it, in their language; an
        entry without one reads as a billing draft, as the posting gate
        treats it."""
        self.ensure_one()
        field = self._fields["x_wms_validation_state"]
        labels = dict(field._description_selection(self.env))
        return labels[self.x_wms_validation_state or "draft"]

    # ── DG gate on posting ─────────────────────────────────────────────────

    def _wms_check_posting_approved(self):
        """Refuse to post a 3PL invoice the DG has not confirmed.

        Called by action_post and by write() on ``state = posted``, which every
        posting path reaches: the list and wizard posting, the autopost cron
        (``_post``) and a direct write.
        """
        for move in self.filtered("x_wms_needs_approval"):
            if move.x_wms_validation_state != "invoiced":
                raise UserError(
                    _(
                        "Invoice '%s' cannot be posted. "
                        "It must first be validated by Resp. Admin and confirmed by DG. "
                        "Current billing state: %s",
                        # A draft has no number yet: its display name still
                        # reads, "Draft Invoice" or "Draft Credit Note".
                        move.display_name,
                        move._wms_validation_state_label(),
                    )
                )
            move._wms_check_billing_currency()

    def _wms_check_billing_currency(self):
        """A 3PL invoice is in its company's currency, the one of the tariffs
        it bills: a draft left in another currency from before that rule is
        neither approved nor posted. A credit note keeps the currency of the
        invoice it reverses, so a posted invoice can still be reversed.

        A 3PL invoice is recognised as the approval gate does
        (``_wms_has_approval_marker``): the contract's own invoicing (OCA)
        produced some without a 3PL identity, carrying ``wms_*`` lines."""
        for move in self:
            if (
                move.move_type != "out_invoice"
                or move.currency_id == move.company_id.currency_id
                or not move._wms_has_approval_marker()
            ):
                continue
            # sudo: who approves does not necessarily read the contract.
            lines = move.sudo().invoice_line_ids
            contract = (
                move.sudo().x_wms_contract_id
                or lines.contract_line_id.contract_id[:1]
                or lines.wms_regularisation_origin_id.move_id.x_wms_contract_id[:1]
            )
            if contract:
                raise contract._wms_currency_error(move.currency_id)
            raise ValidationError(
                _(
                    "3PL invoice '%(invoice)s' must be in %(currency)s, the "
                    "currency of its company '%(company)s', and not in "
                    "%(other)s: 3PL tariffs are amounts in %(currency)s.",
                    invoice=move.display_name,
                    currency=move.company_id.currency_id.name,
                    company=move.company_id.display_name,
                    other=move.currency_id.name,
                )
            )

    def _wms_credits_a_3pl_invoice(self):
        """A credit note of a 3PL invoice, whether or not it carries the 3PL
        approval itself: what the credit note cap counts."""
        self.ensure_one()
        return bool(
            self.move_type == "out_refund" and self._wms_3pl_invoices_above()
        )

    def _wms_3pl_invoices_above(self):
        """The 3PL invoices among the moves this one reverses, at any depth,
        readable or not: each caps the credits of its own reversals
        (``_wms_posted_credits``), whatever the root above it. Links that
        loop back, which Odoo does not prevent, are followed once."""
        # sudo: the credited invoice counts whoever may read it.
        seen = self.sudo()
        move = seen.reversed_entry_id
        found = self.sudo().browse()
        while move and move not in seen:
            if move.move_type == "out_invoice" and move.x_wms_needs_approval:
                found |= move
            seen |= move
            move = move.reversed_entry_id
        return found

    def _wms_in_3pl_tree(self):
        """A 3PL invoice, or a move among the reversals of one."""
        return bool(
            (self.move_type == "out_invoice" and self.x_wms_needs_approval)
            or self._wms_3pl_invoices_above()
        )

    def _wms_is_3pl_invoice(self):
        self.ensure_one()
        return self.move_type == "out_invoice" and self.x_wms_needs_approval

    def _wms_capping_invoices(self):
        """The 3PL invoices whose credit cap counts these moves: each that is
        one, against the credits it already has, and every 3PL invoice above
        them (``_wms_3pl_invoices_above``)."""
        # sudo: the credited invoice counts whoever may read it.
        moves = self.sudo()
        own = moves.filtered(lambda move: move._wms_is_3pl_invoice())
        return moves.browse().union(
            [own, *(move._wms_3pl_invoices_above() for move in moves)]
        )

    def _wms_check_credit_within_invoice(self):
        """The credit notes of each of these 3PL invoices never exceed its
        total, nor its untaxed amount, nor any tax part (``_wms_tax_part``) it
        charged, on the sign it charged it (``_wms_part_overcredited``); nor
        credit a tax part it never charged. The reversal of a credit note
        gives back what that credit note took.

        The one evaluation of the cap, run by ``_credit_cap_guard`` after any
        operation that may change what it reads, on the invoices above the
        moves touched before and after it: the raise rolls the operation
        back. Compared in the invoice's currency: every posted credit note
        under it, net of the posted reversals of credit notes
        (``_wms_posted_credits``), against the invoice total, then part by
        part (``_wms_credit_parts_left``), with no compensation between the
        parts. Whoever runs it, the superuser included: an exceptional repair
        still leaves the cap satisfied.
        """
        invoices = self.sudo().filtered(lambda move: move._wms_is_3pl_invoice())
        if not invoices:
            return
        invoices = invoices.sorted("id")
        # Raw SQL for concurrency: a row lock alone does not show, under
        # REPEATABLE READ, a credit note committed after this transaction
        # began; a write on the invoice row does, by making the later of two
        # simultaneous credits fail to serialize, and retry. Locked in the
        # order of their ids, so that two such checks never deadlock.
        self.env.cr.execute(
            """
            UPDATE account_move SET write_date = write_date
             WHERE id IN (
                SELECT id FROM account_move WHERE id IN %s ORDER BY id FOR UPDATE
             )
            """,
            (tuple(invoices.ids),),
        )
        for invoice in invoices:
            currency = invoice.currency_id
            charged = invoice._wms_credit_parts(currency)
            left = invoice._wms_credit_parts_left(invoice._wms_posted_credits(), currency)
            # The total credited is the sum of the converted parts, the
            # figure the parts are checked on (``_wms_credit_parts``).
            credited = sum(charged.values()) - sum(left.values())
            if currency.compare_amounts(credited, invoice.amount_total) > 0:
                raise UserError(
                    _(
                        "The credit notes of invoice %(invoice)s would total "
                        "%(credited)s, more than its %(total)s.",
                        invoice=invoice.display_name,
                        credited=currency.format(credited),
                        total=currency.format(invoice.amount_total),
                    )
                )
            for key, amount in left.items():
                if self._wms_part_overcredited(charged.get(key, 0.0), amount, currency):
                    raise UserError(
                        _(
                            "The credit notes of invoice %(invoice)s would credit "
                            "%(credited)s on %(part)s, more than its %(total)s.",
                            invoice=invoice.display_name,
                            part=self._wms_credit_part_label(key),
                            credited=currency.format(charged.get(key, 0.0) - amount),
                            total=currency.format(charged.get(key, 0.0)),
                        )
                    )

    def _wms_posted_3pl_tree_moves(self):
        """The posted moves among these of a 3PL reversal tree
        (``_wms_in_3pl_tree``): what the credit cap reads, frozen."""
        # sudo: a move hidden from the reader still counts.
        return self.sudo().filtered(
            lambda move: move.state == "posted" and move._wms_in_3pl_tree()
        )

    def _wms_check_3pl_tree_kept(self, operation, parent_id=False):
        """The life and the place of a move in a 3PL reversal tree, which the
        credit cap reads, change only by a new entry.

        A posted move of the tree, the 3PL invoice itself included, is never
        reset to draft, cancelled, deleted, retyped, relinked, nor changed in
        what converts its amounts (``_POSTED_TREE_MOVE_FIELDS``), whoever asks,
        the DG and the superuser included: it is corrected by a reversal, as
        "Reverse and create invoice" does. A posted move never joins a tree
        either. A move of the tree with reversals of its own is never deleted:
        the database would clear their link (``reversed_entry_id``, ON DELETE
        SET NULL), and their credits would leave the cap. A move of the tree
        keeps its link, and a move with reversals never joins one, but for the
        superuser and the billing: Odoo itself sets the link at creation, or
        from empty on a fresh credit note (``_set_reversed_entry``). What a
        draft may still change is checked by the cap itself.

        ``operation``: ``reset``, ``cancel``, ``delete``, ``retype``,
        ``change`` or ``relink`` (to ``parent_id``). Called before anything is
        done: Odoo's reset deletes the analytic entries first, and its batch
        reset catches the refusal without rolling it back.
        """
        labels = {
            "reset": _("reset to draft"),
            "cancel": _("cancelled"),
            "delete": _("deleted"),
            "retype": _("switched to another type"),
            "change": _("changed"),
        }
        # sudo: the tree counts whoever may read its moves.
        moves = self.sudo()
        parent = moves.browse(parent_id or [])
        joins_tree = False
        if operation == "relink":
            moves = moves.filtered(lambda move: move.reversed_entry_id != parent)
            joins_tree = bool(parent) and parent._wms_in_3pl_tree()
        posted = moves.filtered(
            lambda move: move.state == "posted"
            and (joins_tree or move._wms_in_3pl_tree())
            and not (operation == "reset" and move._wms_may_reset_posted_3pl_entry())
        )
        if posted and operation == "relink":
            posted[:1]._wms_raise_credited_invoice_changed()
        if posted:
            raise UserError(
                _(
                    "%(move)s cannot be %(operation)s: it is a posted entry of a "
                    "3PL invoice or of its credit notes, which is corrected by a "
                    "reversal only.",
                    move=posted[:1].display_name,
                    operation=labels[operation],
                )
            )
        if operation == "delete":
            reversed_moves = moves.filtered(
                lambda move: move.reversal_move_ids and move._wms_in_3pl_tree()
            )
            if reversed_moves:
                move = reversed_moves[:1]
                raise UserError(
                    _(
                        "%(move)s cannot be deleted: it is reversed by "
                        "%(reversals)s, which count against a 3PL invoice.",
                        move=move.display_name,
                        reversals=", ".join(move.reversal_move_ids.mapped("display_name")),
                    )
                )
        if operation == "relink" and joins_tree:
            # Posted entries never join a 3PL tree, not even through a draft
            # above them, whoever relinks it.
            for move in moves.filtered(lambda move: move._wms_posted_credits()):
                move._wms_raise_credited_invoice_changed()
        if operation != "relink" or self.env.su or has_evidence_write_capability(self):
            return
        for move in moves:
            # A move with reversals of its own would bring them under a 3PL
            # invoice.
            if move._wms_in_3pl_tree() or (move.reversal_move_ids and joins_tree):
                move._wms_raise_credited_invoice_changed()

    def _wms_may_reset_posted_3pl_entry(self):
        """Whether this posted move of a 3PL reversal tree may be reset to
        draft (``_wms_check_3pl_tree_kept``).

        Decision of 2026-10-18 (Rachid, « A »): never, by anyone, the DG and
        the superuser included; a posted 3PL invoice is corrected by
        "Reverse and create invoice". Should the DG ever get back the reset of a
        posted 3PL invoice, only this changes, to
        ``self._wms_is_3pl_invoice() and self.env.user.has_group(
        "wms_3pl_billing.group_dg")``: the cap then judges the draft left
        under its credit notes (``_credit_cap_guard``)."""
        self.ensure_one()
        return False

    def _wms_check_posted_3pl_lines_kept(self, operation):
        """No line is added to, nor deleted from, a posted move of a 3PL
        reversal tree, by anyone, the superuser included, ``force_delete``
        or not: the credit cap reads them (``_wms_check_3pl_tree_kept``)."""
        posted = self._wms_posted_3pl_tree_moves()
        if posted:
            raise UserError(
                _(
                    "The lines of the posted entry %(move)s cannot be "
                    "%(operation)s: it counts under the credit cap of a 3PL "
                    "invoice.",
                    move=posted[:1].display_name,
                    operation=operation,
                )
            )

    def _wms_raise_credited_invoice_changed(self):
        raise UserError(
            _(
                "The invoice credited by %(move)s cannot change: the "
                "credit notes of a 3PL invoice are capped on its total.",
                move=self.display_name,
            )
        )

    def _wms_moves_changing(self, vals, field_names):
        """The moves among these whose value of one of ``field_names`` the
        write of ``vals`` changes."""

        def changes(move):
            for name in field_names:
                field = move._fields[name]
                value = field.convert_to_record(field.convert_to_cache(vals[name], move), move)
                if value != move[name]:
                    return True
            return False

        return self.filtered(changes)

    def _wms_check_3pl_tree_written(self, vals):
        """A write keeps the life and the place of a posted move of a 3PL
        reversal tree (``_wms_check_3pl_tree_kept``)."""
        if vals.get("state", "posted") != "posted":
            self.filtered(lambda move: move.state == "posted")._wms_check_3pl_tree_kept(
                "reset" if vals["state"] == "draft" else "cancel"
            )
        if "reversed_entry_id" in vals:
            self._wms_check_3pl_tree_kept("relink", vals["reversed_entry_id"])
        if "move_type" in vals:
            self._wms_moves_changing(vals, ["move_type"])._wms_check_3pl_tree_kept("retype")
        others = _POSTED_TREE_MOVE_FIELDS - {"move_type", "reversed_entry_id"}
        if others & vals.keys():
            self._wms_moves_changing(vals, others & vals.keys())._wms_check_3pl_tree_kept(
                "change"
            )

    def action_post(self):
        """Override to block posting of 3PL invoices that are not DG-confirmed."""
        self._wms_check_posting_approved()
        protected_self = with_evidence_write_capability(self)
        return super(AccountMove, protected_self).action_post()

    def _wms_has_financial_evidence(self):
        """Extension point: whether this move contains immutable evidence."""
        self.ensure_one()
        line_ids = self.line_ids.ids
        if not line_ids:
            return False
        # TASK-055 owns these pallet links. sudo is restricted to an
        # existence check against this move's exact invoice lines.
        return bool(
            self.env["wms.pallet"]
            .sudo()
            .search_count(
                [
                    ("risk_coverage_invoice_line_id", "in", line_ids),
                ]
            )
        )

    def _wms_financial_evidence_moves(self):
        if has_evidence_write_capability(self):
            return self.browse()
        return self.filtered(lambda move: move._wms_has_financial_evidence())

    def _wms_check_financial_evidence_lifecycle(self, operation):
        if self._wms_financial_evidence_moves():
            raise UserError(
                _(
                    "This invoice cannot be %(operation)s because it is "
                    "immutable financial evidence.",
                    operation=operation,
                )
            )

    def write(self, vals):
        touched = _LOCKED_MOVE_FINANCIAL_FIELDS & vals.keys()
        if touched and self._wms_financial_evidence_moves():
            raise UserError(
                _(
                    "This invoice is immutable financial evidence: %(fields)s.",
                    fields=", ".join(sorted(touched)),
                )
            )
        self._wms_check_month_end_draft_unchanged(
            _DRAFT_BILLING_MOVE_LOCKED_FIELDS & vals.keys()
        )
        if vals.get("state", "cancel") != "cancel":
            # Même garde que button_draft, pour une écriture directe de l'état.
            self._wms_check_cancelled_3pl_not_revived()
            self._wms_check_services_not_billed_again()
        self._wms_check_3pl_tree_written(vals)
        if vals.get("state") == "posted":
            self._wms_check_posting_approved()
        # A reset invoice can be changed: only the DG resets an approved 3PL
        # invoice, and it goes back through the check and the DG approval.
        reset_approved = self.browse()
        if vals.get("state") == "draft":
            reset_approved = self.filtered(
                lambda move: move.state != "draft"
                and move.x_wms_validation_state != "draft"
            )
            if (
                reset_approved
                and not self.env.su
                and not self.env.user.has_group("wms_3pl_billing.group_dg")
            ):
                raise UserError(
                    _("Only users in the Billing DG group can reset an approved invoice.")
                )
        if "x_wms_validation_state" in vals and not has_evidence_write_capability(self):
            raise UserError(
                _("3PL invoice validation state cannot be changed directly.")
            )
        wms_identified = self.filtered(
            lambda move: (
                move.x_wms_contract_id
                or move.x_wms_period_start
                or move.x_wms_period_end
            )
        )
        if (
            _WMS_IDENTITY_FIELDS.intersection(vals)
            and wms_identified
            and not has_evidence_write_capability(self)
        ):
            raise UserError(_("3PL invoice identity cannot be changed directly."))
        if (
            any(
                vals.get(field_name)
                for field_name in (
                    "x_wms_contract_id",
                    "x_wms_period_start",
                    "x_wms_period_end",
                )
            )
            and not wms_identified
            and not has_evidence_write_capability(self)
        ):
            raise UserError(_("3PL invoice identity cannot be changed directly."))
        if "x_wms_needs_approval" in vals and not self.env.su:
            raise UserError(
                _("The 3PL approval requirement of an invoice cannot be lifted.")
            )
        if (
            "x_wms_month_redone" in vals
            and not self.env.su
            and not has_evidence_write_capability(self)
        ):
            raise UserError(
                _("Only the month-end billing records that it redid a month.")
            )
        # Checked before anything is written: the lines of a month-end draft
        # refuse any other change themselves, whichever invoice's write
        # reaches them; this one only lets Odoo resynchronise the taxes of
        # lines added by hand.
        granted = self
        drafts = self._wms_locked_month_end_drafts()
        if (
            drafts
            and (vals.get("line_ids") or vals.get("invoice_line_ids"))
            and drafts._wms_check_hand_line_commands(vals)
        ):
            granted = _with_draft_sync_grant(self, drafts)
        # The state, type and link of a move decide whether it credits a 3PL
        # invoice or gives back (``_wms_posted_credits``), the approval flag
        # whether it caps credits: the cap reads them after the write, a link
        # and the posting written together.
        structural = bool(
            {"state", "move_type", "reversed_entry_id", "x_wms_needs_approval"}
            & vals.keys()
        )
        with _credit_cap_guard(self, structural=structural):
            res = super(AccountMove, granted).write(vals)
            if reset_approved:
                with_evidence_write_capability(reset_approved).write(
                    {"x_wms_validation_state": "draft"}
                )
            if {
                "x_wms_contract_id",
                "x_wms_validation_state",
                "invoice_line_ids",
                "line_ids",
            }.intersection(vals):
                self._wms_mark_needs_approval()
        return res

    def _wms_is_never_posted_draft(self):
        """A draft that was never posted: no number used, nothing sent, no
        payment. Only its evidence can be released."""
        self.ensure_one()
        return self.state == "draft" and not self.posted_before

    def _wms_is_unapproved_3pl_invoice(self):
        """A month-end 3PL invoice not yet approved. Its identity cannot be
        changed by hand. Cancelled too: reset to draft, it would be posted."""
        self.ensure_one()
        return bool(
            self.move_type == "out_invoice"
            and self.x_wms_contract_id
            and self.state != "posted"
            and self.x_wms_validation_state != "invoiced"
        )

    def _wms_is_month_end_draft(self):
        """An unapproved 3PL invoice built by the month-end billing, whose 3PL
        lines nobody changes by hand. Not the replacement of "Reverse and
        create invoice": the correction is made on it, before its approval."""
        self.ensure_one()
        if not self._wms_is_unapproved_3pl_invoice():
            return False
        others = self._wms_live_period_invoices(
            {
                "x_wms_contract_id": self.x_wms_contract_id.id,
                "x_wms_period_start": self.x_wms_period_start,
                "x_wms_period_end": self.x_wms_period_end,
            }
        ) - self
        return not (others and all(move._wms_is_fully_reversed() for move in others))

    def _wms_check_month_end_draft_unchanged(self, fields):
        """The taxes, fiscal position and cash rounding of a month-end draft
        set its billed total, as its lines do: the month-end billing alone
        writes them."""
        if not fields or self.env.su or has_evidence_write_capability(self):
            return
        # sudo: who edits the invoice does not necessarily read its period.
        if any(move._wms_is_month_end_draft() for move in self.sudo()):
            raise UserError(
                _(
                    "This 3PL invoice is computed by the month-end billing: "
                    "%(fields)s cannot be changed by hand. Cancel the invoice "
                    "and bill the month again.",
                    fields=", ".join(sorted(fields)),
                )
            )

    def _wms_locked_month_end_drafts(self):
        """The month-end drafts among these invoices whose lines the caller
        may not change at will: everyone but the superuser, the billing
        (evidence capability) and Odoo's synchronisation after a change
        allowed by hand (``_granted_sync``)."""
        if self.env.su or has_evidence_write_capability(self):
            return self.browse()
        scope = self.env.cr.cache.get(_DRAFT_SYNC_SCOPE_KEY) or frozenset()
        # sudo: who edits the invoice does not necessarily read its period.
        return (
            self.sudo()
            .filtered(lambda move: move.id not in scope and move._wms_is_month_end_draft())
            .with_env(self.env)
        )

    def _wms_check_hand_line_commands(self, vals):
        """The line commands written on these month-end drafts either only
        edit what stays editable on existing lines (header fields may come
        along, under their own guards), or only add lines a user may add by
        hand, with nothing else in the same write. Returns whether lines are
        added: only then does Odoo resynchronise the taxes."""
        commands = [*vals.get("line_ids", ()), *vals.get("invoice_line_ids", ())]
        Line = self.env["account.move.line"]
        if all(
            command[0] == Command.UPDATE
            and set(command[2]) <= _DRAFT_LINE_EDITABLE_FIELDS
            for command in commands
        ):
            return False
        added = all(
            command[0] == Command.CREATE
            and all(Line._wms_is_hand_added_line(command[2], move) for move in self)
            for command in commands
        )
        if not added or set(vals) - {"line_ids", "invoice_line_ids"}:
            Line._wms_raise_hand_change_refused()
        return True

    def action_update_fpos_values(self):
        # The button recomputes the taxes of every line from the fiscal position.
        self._wms_check_month_end_draft_unchanged({"tax_ids"})
        return super().action_update_fpos_values()

    def _wms_release_never_posted_evidence(self):
        """Give the evidence of these never-posted drafts back to the
        month-end billing, which rebuilds the period once. Extension point:
        each one-way link checks the move itself (wms_forfait_overrun extends
        it with its overrun episodes). The services and the frozen storage
        basis of a cancelled invoice need no release: both read its state."""
        lines = self.sudo().line_ids
        self.env["wms.pallet"]._wms_release_risk_coverage(lines)

    def button_cancel(self):
        """A draft that was never posted is cancelled with its evidence
        released; a posted invoice carrying evidence goes through a credit
        note."""
        # Read whatever the caller's capability: the billing code cancelling a
        # draft releases its evidence too.
        evidence = self.filtered(lambda move: move._wms_has_financial_evidence())
        releasable = evidence.filtered(lambda move: move._wms_is_never_posted_draft())
        (evidence - releasable)._wms_check_financial_evidence_lifecycle(_("cancelled"))
        # Before Odoo resets a posted move to cancel it.
        self._wms_check_3pl_tree_kept("cancel")
        if not evidence:
            return super().button_cancel()
        with self.env.cr.savepoint():
            releasable._wms_release_never_posted_evidence()
            return super(
                AccountMove, with_evidence_write_capability(self)
            ).button_cancel()

    def button_draft(self):
        self._wms_check_financial_evidence_lifecycle(_("reset to draft"))
        # Before Odoo deletes the analytic entries: the batch reset catches
        # the refusal without rolling them back.
        self._wms_check_3pl_tree_kept("reset")
        self._wms_check_cancelled_3pl_not_revived()
        self._wms_check_services_not_billed_again()
        # The whole reset in the cap's savepoint (``_credit_cap_guard``).
        with _credit_cap_guard(self, structural=True):
            return super().button_draft()

    def action_switch_move_type(self):
        """Odoo clears the number before it writes the type: the whole switch
        runs in the cap's savepoint (``_credit_cap_guard``). A posted move of
        a 3PL reversal tree never switches (``_wms_check_3pl_tree_kept``)."""
        self._wms_check_3pl_tree_kept("retype")
        with _credit_cap_guard(self, structural=True):
            return super().action_switch_move_type()

    def _wms_check_cancelled_3pl_not_revived(self):
        """A cancelled 3PL invoice never comes back: its cancellation gave its
        evidence to the month-end billing, which bills the period again. The
        rule reads the invoice's 3PL identity, which nobody changes by hand."""
        if self.env.su or has_evidence_write_capability(self):
            return
        cancelled = self.filtered(
            lambda move: move.state == "cancel" and move.x_wms_contract_id
        )
        if cancelled:
            raise UserError(
                _(
                    "The 3PL invoice %(move)s is cancelled and cannot come back: "
                    "the month-end billing bills its period again.",
                    move=cancelled[:1].display_name
                    or cancelled[:1].x_wms_contract_id.display_name,
                )
            )

    def _wms_check_services_not_billed_again(self):
        """Une facture annulée rend ses prestations à la facturation suivante.

        Si l'une d'elles a changé ou a été refacturée depuis, la facture ne
        revient plus : elle la facturerait une seconde fois. Chaque ligne de
        prestations doit encore porter exactement les quantités qu'elle facture.
        """
        # sudo : qui annule une facture ne lit pas forcément les prestations.
        Event = self.env["wms.service.event"].sudo()
        lines = self.filtered(lambda move: move.state == "cancel").invoice_line_ids
        for line in lines.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_service"
        ):
            billed = sum(Event.search([("invoice_line_id", "=", line.id)]).mapped("quantity"))
            if float_compare(billed, line.quantity, precision_digits=2):
                raise UserError(
                    _(
                        "The invoice %(move)s cannot be reset to draft: its "
                        "services changed or were billed again since it was "
                        "cancelled.",
                        move=line.move_id.display_name,
                    )
                )

    @contextmanager
    def _sync_dynamic_lines(self, container):
        with _granted_sync(self.env, super()._sync_dynamic_lines(container)):
            yield

    def unlink(self):
        self._wms_check_financial_evidence_lifecycle(_("deleted"))
        self._wms_check_3pl_tree_kept("delete")
        # Deleting the whole invoice deletes its lines: the draft line lock
        # guards removing one of them, not this.
        with _credit_cap_guard(self):
            return super(
                AccountMove, self.with_context(_wms_move_unlink=_MOVE_UNLINK_TOKEN)
            ).unlink()

    def _wms_print_period(self):
        """Billing period of a 3PL invoice, in the language of the print."""
        self.ensure_one()
        if not (self.x_wms_period_start and self.x_wms_period_end):
            return ""
        return _(
            "From %(start)s to %(end)s",
            start=format_date(self.env, self.x_wms_period_start),
            end=format_date(self.env, self.x_wms_period_end),
        )

    def _wms_print_origin(self):
        """Contract type and temperature regimes, printed as the invoice origin.

        The regime is defined on wms.zone.category by wms_onssa_ma, which this
        module does not depend on: without it, the origin is the contract
        type alone.
        """
        self.ensure_one()
        contract = self.x_wms_contract_id
        parts = []
        # The type frozen on the lines at issue (INV-110): a contract that
        # switched since does not relabel an invoice already sent. Lines
        # older than that snapshot fall back to the current type.
        issued = [
            t for t in self.invoice_line_ids.mapped("wms_contract_type_at_issue") if t
        ]
        contract_type = (issued and issued[0]) or contract.wms_contract_type
        if contract_type:
            types = dict(
                contract._fields["wms_contract_type"]._description_selection(self.env)
            )
            parts.append(types[contract_type])
        # sudo: only the regime label of these reference records is printed,
        # and a user allowed to print the invoice need not read
        # wms.zone.category (stock and finance groups only).
        categories = contract.sudo().wms_allowed_category_ids
        if "temperature_regime" in categories._fields:
            regimes = set(categories.mapped("temperature_regime"))
            labels = [
                label
                for code, label in categories._fields[
                    "temperature_regime"
                ]._description_selection(self.env)
                if code in regimes
            ]
            if labels:
                parts.append(" / ".join(labels))
        return " — ".join(parts)


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    # ── TASK-075 — code, contrat d'origine, période, rubrique ──
    # « en amont on ne touche pas [au calcul], en aval on structure » : ces
    # champs ne lisent que ce que contract.line._get_quantity_to_invoice a
    # déjà produit (quantity, contract_line_id) — ils n'écrivent jamais dans
    # une méthode de calcul de quantité et ne changent donc aucun montant.
    wms_billing_code = fields.Selection(
        selection=WMS_BILLING_CODES,
        string="3PL Billing Code",
        compute="_compute_wms_billing_code",
        store=True,
        index=True,
        help="Code d'article, dérivé du qty_type du contrat d'origine (toute "
        "ligne de facture 3PL porte un de ces cinq codes; les lignes hors "
        "facturation 3PL restent vides).",
    )
    wms_contract_origin_id = fields.Many2one(
        "contract.contract",
        string="3PL Source Contract",
        related="contract_line_id.contract_id",
        store=True,
        index=True,
        help="Contrat d'origine de la ligne : chaque ligne de facture 3PL doit "
        "être rattachable à ce qui l'a produite.",
    )
    wms_period_start = fields.Date(
        related="move_id.x_wms_period_start",
        store=True,
        string="3PL Period Start",
        help="Période de facturation portée par la facture.",
    )
    wms_period_end = fields.Date(
        related="move_id.x_wms_period_end",
        store=True,
        string="3PL Period End",
    )
    wms_origin_month = fields.Date(
        string="3PL Month of Origin",
        readonly=True,
        copy=False,
        index=True,
        help="First day of the month a late item belongs to: entered after "
        "that month's invoice, it is billed on this one. Empty for the items "
        "of the invoice period.",
    )
    wms_forfait_portion = fields.Selection(
        selection=[
            ("forfait", "Forfait"),
            ("overrun", "Dépassement"),
        ],
        string="3PL Forfait Portion",
        readonly=True,
        index=True,
        help="Part que cette ligne facture sur une ligne de contrat « Forfait "
        "» : le forfait lui-même, ou son dépassement. Posée à la "
        "génération de la facture, jamais recalculée : le dépassement "
        "dépend d'épisodes d'occupation datés, et un tarif modifié après "
        "coup ne doit pas réécrire une facture émise.",
    )
    wms_invoice_rubric = fields.Selection(
        selection=[
            ("A", "A — Couvert par le forfait"),
            ("B", "B — Hors forfait et dépassements"),
        ],
        string="3PL Invoice Rubric",
        compute="_compute_wms_invoice_rubric",
        store=True,
        index=True,
        help="Structure de la facture forfaitaire en deux rubriques, calculée "
        "jamais saisie. Vide sur une facture non-3PL ou quand le contrat "
        "d'origine n'est pas Forfaitaire : la notion de rubrique ne "
        "s'applique qu'aux factures forfaitaires.",
    )
    wms_contract_type_at_issue = fields.Selection(
        # Même sélection que contract.contract.wms_contract_type.
        selection=[
            ("non_forfaitaire", "Non forfaitaire"),
            ("forfaitaire", "Forfaitaire"),
        ],
        string="3PL Contract Type at Issue",
        readonly=True,
        copy=False,
        help="Régime contractuel en vigueur à l'émission de la ligne, posé une "
        "fois à la création et jamais recalculé : la rubrique A/B se lit "
        "sur ce cliché, si bien qu'une bascule ultérieure du contrat ne "
        "réécrit pas une facture déjà émise. Vide sur les lignes "
        "antérieures à ce gel, qui gardent la lecture du régime courant.",
    )

    # ── TASK-077 — base retenue et régularisation sur valeur réelle ───
    # Ces champs sont la trace de CE QUI A ÉTÉ FACTURÉ, posés une fois à la
    # génération (contract_contract._wms_invoice_line_command) et jamais
    # recalculés : la régularisation autorise une correction après coup, et une
    # correction n'a de sens que contre une base figée. Recalculer la base
    # au moment de régulariser reviendrait à réémettre un montant complet,
    # exactement ce qu'INV-115 interdit.
    wms_surplus_basis = fields.Selection(
        selection=[
            ("estimated", "Estimée au prorata"),
            ("real", "Valeur réelle déclarée"),
        ],
        string="Base du surplus",
        readonly=True,
        copy=False,
        help="Base sur laquelle la couverture du risque sur dépassement a été "
        "facturée : la valeur réelle du surplus si le client l'avait "
        "communiquée, son estimation au prorata sinon — jamais les deux. "
        "Figée à l'émission; une régularisation ultérieure ne la réécrit "
        "pas, elle ajoute son écart en regard.",
    )
    wms_surplus_overrun_pallets = fields.Float(
        string="Palettes en dépassement",
        digits=(16, 2),
        readonly=True,
        copy=False,
        help="Nombre de palettes en dépassement retenu, tel qu'il a été "
        "qualifié (volume soutenu d'un épisode d'au moins 48 h, jamais le "
        "pic). Reproduit ici comme preuve, jamais recalculé.",
    )
    wms_surplus_value = fields.Monetary(
        string="Valeur du surplus retenue",
        currency_field="currency_id",
        readonly=True,
        copy=False,
        help="Valeur du surplus sur laquelle le montant a été calculé.",
    )
    wms_surplus_rate = fields.Float(
        string="Taux de couverture appliqué (%)",
        digits=(10, 4),
        readonly=True,
        copy=False,
        help="Taux de couverture du risque appliqué à l'émission. Figé : un "
        "taux renégocié après coup ne doit pas changer l'écart d'une "
        "régularisation portant sur une facture déjà partie.",
    )
    wms_surplus_real_value = fields.Monetary(
        string="Valeur réelle du surplus déclarée",
        currency_field="currency_id",
        copy=False,
        help="Valeur réelle du surplus, communiquée par le client APRÈS "
        "l'émission (clause finale). La renseigner ne change aucun "
        "montant : elle alimente l'action de régularisation, qui émet "
        "l'écart et lui seul. Saisie restreinte au Resp. Admin, comme "
        "toute donnée de valeur déclarée.",
    )
    wms_regularisation_origin_id = fields.Many2one(
        "account.move.line",
        string="Régularise la ligne",
        readonly=True,
        index=True,
        copy=False,
        ondelete="set null",
        help="Ligne de couverture du risque sur dépassement que cette ligne "
        "régularise. C'est ce lien qui rattache la régularisation à sa "
        "période d'origine, la facture de régularisation ne portant "
        "délibérément aucune identité de période 3PL.",
    )
    wms_regularisation_line_ids = fields.One2many(
        "account.move.line",
        "wms_regularisation_origin_id",
        string="Régularisations",
    )
    wms_regularisation_delta = fields.Monetary(
        string="Écart régularisé",
        currency_field="currency_id",
        readonly=True,
        copy=False,
        help="Écart signé porté par cette ligne de régularisation : négatif "
        "pour un avoir, positif pour un complément. Le signe est porté ici "
        "et non déduit du type de pièce, pour que le cumul d'une période se "
        "lise par une simple somme.",
    )
    wms_surplus_total_billed = fields.Monetary(
        string="Cumul facturé sur le surplus",
        currency_field="currency_id",
        compute="_compute_wms_surplus_total_billed",
        help="Montant initial de la ligne plus la somme signée de ses "
        "régularisations. C'est le montant réellement dû au titre pour la "
        "période : il doit converger vers la valeur réelle × taux, jamais "
        "s'en écarter par accumulation.",
    )

    @api.depends(
        "price_subtotal",
        "wms_regularisation_line_ids.wms_regularisation_delta",
    )
    def _compute_wms_surplus_total_billed(self):
        for line in self:
            line.wms_surplus_total_billed = line.price_subtotal + sum(
                line.wms_regularisation_line_ids.mapped("wms_regularisation_delta")
            )

    @api.constrains("wms_surplus_real_value")
    def _check_wms_surplus_real_value(self):
        # A negative value would bill a negative insured value: the
        # regularisation would credit more than was ever billed.
        if any(line.wms_surplus_real_value < 0 for line in self):
            raise ValidationError(
                _(
                    "The real surplus value declared by the customer cannot "
                    "be negative."
                )
            )

    @api.depends("contract_line_id.qty_type")
    def _compute_wms_billing_code(self):
        for line in self:
            line.wms_billing_code = _WMS_QTY_TYPE_TO_CODE.get(
                line.contract_line_id.qty_type, False
            )

    @api.depends(
        "wms_billing_code",
        "wms_forfait_portion",
        "wms_contract_type_at_issue",
        "contract_line_id.qty_type",
        "contract_line_id.contract_id.wms_contract_type",
    )
    def _compute_wms_invoice_rubric(self):
        for line in self:
            contract = line.contract_line_id.contract_id
            # Le régime lu est celui figé à l'émission de la ligne (INV-110) :
            # une facture déjà partie ne change pas de rubrique parce que le
            # contrat a basculé depuis. Les lignes antérieures à ce gel n'ont
            # pas de cliché et gardent la lecture du régime courant.
            regime = line.wms_contract_type_at_issue or contract.wms_contract_type
            if not contract or regime != "forfaitaire" or not line.wms_billing_code:
                line.wms_invoice_rubric = False
                continue
            if line.wms_billing_code in ("SERV", "RISK-OVR"):
                # Rubrique B : tout Services accessoires (INV-110), et
                # la couverture du risque sur dépassement (INV-116) — par
                # définition hors forfait, puisqu'elle ne naît que de ce que
                # le forfait ne couvre plus.
                line.wms_invoice_rubric = "B"
                continue
            if line.contract_line_id.qty_type == "wms_forfait":
                # INV-110 se lit désormais sur la ligne elle-même : le forfait
                # et son dépassement sont deux lignes distinctes, chacune
                # portant sa part dans wms_forfait_portion.
                #
                # L'ancienne lecture — « quantity > forfait_amount ⇒ B » —
                # basculait TOUTE la ligne fusionnée en B dès le premier
                # dépassement, si bien que le sous-total A affichait zéro un
                # mois où le forfait avait pourtant été intégralement consommé.
                # Elle relisait de surcroît le tarif courant, modifiable après
                # émission, pour classer une facture déjà partie.
                line.wms_invoice_rubric = (
                    "B" if line.wms_forfait_portion == "overrun" else "A"
                )
                continue
            # STO / STO-LW / HAND / RISK : couverts par le forfait (rubrique A)
            # sur un contrat Forfaitaire.
            line.wms_invoice_rubric = "A"

    def _copy_data_extend_business_fields(self, values):
        """A credit note and the replacement invoice of "Reverse and create
        invoice" keep the month of origin of a late line."""
        res = super()._copy_data_extend_business_fields(values)
        if self.wms_origin_month:
            values["wms_origin_month"] = self.wms_origin_month
        return res

    @api.model_create_multi
    def create(self, vals_list):
        if not has_evidence_write_capability(self):
            target_move_ids = {
                vals.get("move_id") for vals in vals_list if vals.get("move_id")
            }
            evidence_moves = (
                self.env["account.move"]
                .browse(target_move_ids)
                ._wms_financial_evidence_moves()
            )
            if evidence_moves:
                raise UserError(
                    _(
                        "Lines cannot be added to an invoice that is immutable "
                        "financial evidence."
                    )
                )
        if (
            (
                any(vals.get("wms_regularisation_origin_id") for vals in vals_list)
                or self.env.context.get("default_wms_regularisation_origin_id")
            )
            and not self.env.su
            and not has_evidence_write_capability(self)
        ):
            # Le cumul régularisé d'une ligne se lit par ce lien : seule
            # l'action de régularisation le pose.
            raise UserError(
                _(
                    "The regularisation origin of an invoice line is set by "
                    "the regularisation action only."
                )
            )
        self._wms_freeze_contract_type(vals_list)
        moves = self.env["account.move"].browse(
            {vals["move_id"] for vals in vals_list if vals.get("move_id")}
        )
        # Odoo adds the cost of goods sold lines once the move is posted
        # (``_post``, ``_create_cogs_lines``); they stay out of its untaxed
        # and tax totals, which the credit cap reads.
        moves.browse(
            {
                vals["move_id"]
                for vals in vals_list
                if vals.get("move_id") and vals.get("display_type") != "cogs"
            }
        )._wms_check_posted_3pl_lines_kept(_("added"))
        # Checked before anything is created: a month-end draft only takes
        # lines a user may add by hand, then Odoo resynchronises its taxes.
        granted = self
        drafts = moves._wms_locked_month_end_drafts()
        if drafts:
            if not all(
                self._wms_is_hand_added_line(vals, drafts.browse(vals["move_id"]))
                for vals in vals_list
                if vals.get("move_id") in drafts.ids
            ):
                self._wms_raise_hand_change_refused()
            granted = _with_draft_sync_grant(self, drafts)
        with _credit_cap_guard(moves):
            lines = super(AccountMoveLine, granted).create(vals_list).with_env(self.env)
            # sudo: who adds the line does not necessarily read its invoice.
            _credit_cap_note(lines.sudo().move_id)
            lines.move_id._wms_mark_needs_approval()
        return lines

    @api.model
    def _wms_is_hand_added_line(self, vals, move):
        """A line a user may add by hand to the month-end draft ``move``: a
        product, section or note line whose amounts and taxes Odoo computes,
        with no 3PL link, judged on its values and the context defaults Odoo
        will apply to it. No command on other records but its taxes: it could
        reach the existing lines."""
        values = {
            name[len("default_") :]: value
            for name, value in self.env.context.items()
            if name.startswith("default_") and name[len("default_") :] in self._fields
        }
        values.update(vals)
        display_type = values.get("display_type")
        if not display_type:
            # As Odoo types a line given none (_compute_display_type).
            account = self.env["account.account"].sudo().browse(values.get("account_id"))
            display_type = (
                "payment_term"
                if account.account_type in ("asset_receivable", "liability_payable")
                else "product"
            )
        return (
            display_type in _HAND_ADDED_LINE_TYPES
            and not any(
                name in _HAND_ADDED_LINE_FORBIDDEN_FIELDS
                or name.startswith("wms_")
                # Odoo's synchronisation state (``*_needed``, ``*_dirty``):
                # a value given here would drive the resynchronisation.
                or not self._wms_is_stored_write(name)
                for name in values
            )
            and not any(
                isinstance(value, (list, tuple))
                for name, value in values.items()
                if name != "tax_ids"
            )
            # Existing taxes only: a nested update could rewrite a tax's
            # account before the resynchronisation reads it.
            and self._wms_only_picks_taxes(values.get("tax_ids") or [])
            and (values.get("currency_id") or move.currency_id.id) == move.currency_id.id
        )

    @staticmethod
    def _wms_only_picks_taxes(commands):
        """Whether these ``tax_ids`` commands only choose existing taxes:
        ``set``, ``link``, ``unlink`` or ``clear``, or a plain list of ids."""
        allowed = (Command.SET, Command.LINK, Command.UNLINK, Command.CLEAR)
        return all(
            isinstance(command, int)
            or (isinstance(command, (list, tuple)) and command and command[0] in allowed)
            for command in commands
        )

    @api.model
    def _wms_raise_hand_change_refused(self):
        raise UserError(
            _(
                "A 3PL invoice computed by the month-end billing only takes, by "
                "hand, new product, section or note lines without amounts, tax "
                "data or 3PL links of their own, or a new label on a line, one "
                "change at a time. Cancel the invoice and bill the month again."
            )
        )

    @contextmanager
    def _sync_invoice(self, container):
        with _granted_sync(self.env, super()._sync_invoice(container)):
            yield

    @api.model
    def _wms_freeze_contract_type(self, vals_list):
        """Fige le régime contractuel sur chaque ligne 3PL à sa création.

        Point de passage unique de toutes les lignes portant un
        ``contract_line_id`` (génération mensuelle, régularisation sur valeur réelle, services
        accessoires) : la rubrique A/B (INV-110) se lit ensuite sur ce cliché,
        jamais sur l'état courant du contrat.
        """
        ContractLine = self.env["contract.line"]
        for vals in vals_list:
            if vals.get("wms_contract_type_at_issue") or not vals.get("contract_line_id"):
                continue
            contract = ContractLine.browse(vals["contract_line_id"]).contract_id
            if not contract:
                continue
            # Un contrat sans régime renseigné n'est pas Forfaitaire : la ligne
            # est émise hors rubrique, et doit le rester (INV-110).
            vals["wms_contract_type_at_issue"] = (
                contract.wms_contract_type or "non_forfaitaire"
            )

    # ── Régularisation sur la valeur réelle du surplus (TASK-077) ─────

    def _wms_assert_surplus_declaration_rights(self):
        """La valeur déclarée est une donnée restreinte (TASK-077).

        Même barrière pour la saisie de la valeur réelle et pour l'émission
        de la régularisation : les séparer laisserait un utilisateur sans
        droit préparer le chiffre qu'un autre déclencherait.
        """
        if self.env.su:
            return
        if not self.env.user.has_group("wms_3pl_billing.group_resp_admin"):
            raise UserError(
                _(
                    "La valeur réelle du surplus et sa régularisation "
                    "relèvent du Resp. Admin : la valeur déclarée d'un client "
                    "est une donnée restreinte."
                )
            )

    def _wms_assert_regularisable_surplus_line(self):
        """Refuser tout ce qui n'est pas une couverture sur dépassement régularisable."""
        self.ensure_one()
        if self.wms_regularisation_origin_id:
            raise UserError(
                _(
                    "Cette ligne est elle-même une régularisation : elle se "
                    "corrige en régularisant la ligne d'origine, pas en "
                    "empilant les écarts sur un écart."
                )
            )
        if self.wms_billing_code != "RISK-OVR" or not self.wms_surplus_basis:
            raise UserError(
                _(
                    "Seule une ligne de couverture du risque sur dépassement "
                    " émise par le calcul de facturation porte une base "
                    "régularisable."
                )
            )

    def _wms_assert_regularisation_period_open(self):
        """Refus explicite sur un exercice clos (Open Questions).

        Tant que l'exercice comptable de la facture d'origine n'est pas
        clos, la régularisation reste ouverte ; au-delà elle est refusée,
        parce que corriger un exercice clos pose un problème comptable que
        seule la recette comptable peut trancher. Le refus s'appuie sur les
        dates de verrouillage de la société — jamais sur leur variante
        « utilisateur », qu'un conseiller peut franchir : la règle ferme la
        porte, il ne la met pas sur le loquet.
        """
        self.ensure_one()
        move = self.move_id
        company = move.company_id or self.env.company
        locks = [
            lock_date
            for lock_date in (company.fiscalyear_lock_date, company.hard_lock_date)
            if lock_date
        ]
        if not locks:
            return
        lock_date = max(locks)
        origin_date = move.invoice_date or move.date
        if origin_date and origin_date <= lock_date:
            raise UserError(
                _(
                    "La facture d'origine %(move)s est datée du %(date)s, "
                    "dans un exercice clos au %(lock)s : la "
                    "régularisation y est refusée. Une correction sur "
                    "exercice clos est une décision comptable, pas une "
                    "opération de facturation.",
                    move=move.display_name,
                    date=origin_date,
                    lock=lock_date,
                )
            )

    def action_wms_regularise_overrun_insurance(self):
        """Émettre l'ÉCART entre ce qui a été facturé et ce qui est dû (INV-115).

        « Si la valeur réelle du surplus est communiquée ultérieurement, le
        système doit permettre une régularisation sur la base de la valeur
        réelle déclarée ».

        Le montant émis est ``valeur réelle × taux − déjà facturé net``, où
        « déjà facturé net » inclut les régularisations précédentes. Émettre
        ``valeur réelle × taux`` tout court doublerait la facturation : sur
        l'exemple de référence, 850 DH déjà émis sur une estimation de
        500 000 DH puis une valeur réelle de 400 000 DH doivent produire un
        avoir de 170 DH — cumul 680 DH — et non 680 DH de plus, cumul
        1 530 DH.
        """
        self.ensure_one()
        self._wms_assert_surplus_declaration_rights()
        self._wms_assert_regularisable_surplus_line()
        self._wms_assert_regularisation_period_open()

        currency = self.currency_id or self.company_id.currency_id
        real_value = self.wms_surplus_real_value
        # Stored before the constraint: refused here too, never billed.
        if real_value < 0:
            raise UserError(
                _(
                    "The real surplus value declared by the customer cannot "
                    "be negative."
                )
            )
        if not real_value:
            raise UserError(
                _(
                    "Renseignez d'abord la valeur réelle du surplus "
                    "communiquée par le client : sans elle, il n'y a rien à "
                    "régulariser."
                )
            )

        due_total = currency.round(real_value * (self.wms_surplus_rate / 100.0))
        already_billed = currency.round(
            self.price_subtotal
            + sum(self.wms_regularisation_line_ids.mapped("wms_regularisation_delta"))
        )
        delta = currency.round(due_total - already_billed)
        if currency.is_zero(delta):
            raise UserError(
                _(
                    "La valeur réelle déclarée conduit au montant déjà "
                    "facturé (%(amount)s) : il n'y a aucun écart à "
                    "régulariser.",
                    amount=already_billed,
                )
            )

        move = self._wms_create_surplus_regularisation_move(delta, currency)
        _logger.info(
            "wms_3pl_billing: régularisation sur valeur réelle — ligne d'origine=%s "
            "facture=%s période=%s→%s déjà_facturé=%.2f dû=%.2f écart=%.2f "
            "pièce=%s",
            self.id,
            self.move_id.display_name,
            self.wms_period_start,
            self.wms_period_end,
            already_billed,
            due_total,
            delta,
            move.display_name,
        )
        _logger.debug(
            "wms_3pl_billing: régularisation sur valeur réelle — ligne d'origine=%s "
            "valeur_réelle=%.2f valeur_estimée_initiale=%.2f taux=%s%%",
            self.id,
            real_value,
            self.wms_surplus_value,
            self.wms_surplus_rate,
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Régularisation sur valeur réelle"),
            "res_model": "account.move",
            "res_id": move.id,
            "view_mode": "form",
            "target": "current",
        }

    def _wms_create_surplus_regularisation_move(self, delta, currency):
        """Créer l'avoir (écart négatif) ou le complément (écart positif).

        La pièce ne porte DÉLIBÉRÉMENT aucune identité de facturation 3PL
        (``x_wms_contract_id`` / ``x_wms_period_*``) : cette identité est
        contrainte à une seule facture non annulée par contrat et par
        période, si bien qu'un complément la portant entrerait en collision
        avec la facture qu'il corrige. Le rattachement à la période
        d'origine passe donc par ``wms_regularisation_origin_id``, qui pointe
        la ligne facturée elle-même — un lien plus précis que la période.
        Ce lien la soumet aussi à la vérification du Resp. Admin et à la
        confirmation DG, qui la comptabilise (``_wms_has_approval_marker``).
        """
        self.ensure_one()
        origin_move = self.move_id
        price_unit = self.price_unit or 1.0
        label = _(
            "%(name)s — régularisation sur valeur réelle (période "
            "%(start)s→%(end)s, facture %(move)s)",
            name=self.name or "",
            start=self.wms_period_start or origin_move.invoice_date,
            end=self.wms_period_end or origin_move.invoice_date,
            move=origin_move.display_name,
        )
        move_vals = {
            "move_type": "out_refund" if delta < 0.0 else "out_invoice",
            "partner_id": origin_move.partner_id.id,
            "company_id": origin_move.company_id.id,
            "currency_id": currency.id,
            "journal_id": origin_move.journal_id.id,
            # Les taxes sont celles de la ligne d'origine : la pièce garde
            # aussi sa position fiscale, comme une extourne Odoo.
            "fiscal_position_id": origin_move.fiscal_position_id.id,
            "invoice_date": fields.Date.context_today(self),
            "ref": label,
            "invoice_line_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": self.product_id.id,
                        "name": label,
                        "quantity": abs(delta) / price_unit,
                        "price_unit": price_unit,
                        "account_id": self.account_id.id,
                        "tax_ids": [(6, 0, self.tax_ids.ids)],
                        "contract_line_id": self.contract_line_id.id,
                        "wms_regularisation_origin_id": self.id,
                        "wms_regularisation_delta": delta,
                        "wms_surplus_basis": "real",
                        "wms_surplus_overrun_pallets": (
                            self.wms_surplus_overrun_pallets
                        ),
                        "wms_surplus_value": self.wms_surplus_real_value,
                        "wms_surplus_rate": self.wms_surplus_rate,
                    },
                )
            ],
        }
        # The capability lets its line carry the regularisation origin.
        move = with_evidence_write_capability(self.env["account.move"]).create(
            move_vals
        )
        return move.with_env(self.env)

    def _wms_financial_evidence_moves(self, vals=None):
        if has_evidence_write_capability(self):
            return self.env["account.move"]
        moves = self.mapped("move_id")
        if vals and vals.get("move_id"):
            moves |= self.env["account.move"].browse(vals["move_id"])
        return moves._wms_financial_evidence_moves()

    def write(self, vals):
        # TASK-077 : la valeur réelle du surplus reste saisissable après
        # l'émission — c'est tout l'objet de la régularisation — mais
        # elle n'est pas dans _LOCKED_LINE_FINANCIAL_FIELDS parce qu'elle ne
        # change aucun montant : seule l'action de régularisation en émet un.
        # Elle reste en revanche une valeur déclarée, donc restreinte.
        if "wms_surplus_real_value" in vals:
            self._wms_assert_surplus_declaration_rights()
        touched = _LOCKED_LINE_FINANCIAL_FIELDS & vals.keys()
        if touched and self._wms_financial_evidence_moves(vals):
            raise UserError(
                _(
                    "This invoice line belongs to immutable financial evidence: "
                    "%(fields)s.",
                    fields=", ".join(sorted(touched)),
                )
            )
        if touched and self._wms_bills_services():
            raise UserError(
                _(
                    "This invoice line billed services: cancel its invoice "
                    "before changing it."
                )
            )
        self._wms_check_posted_amounts_unchanged(vals)
        if (
            "wms_regularisation_origin_id" in vals
            and not self.env.su
            and not has_evidence_write_capability(self)
        ):
            # Le cumul régularisé d'une ligne se lit par ce lien : seule
            # l'action de régularisation, à la création, le pose.
            raise UserError(
                _(
                    "The regularisation origin of an invoice line is set by "
                    "the regularisation action only."
                )
            )
        if "contract_line_id" in vals and self._wms_unlinks_unapproved_billing(
            vals["contract_line_id"]
        ):
            raise UserError(
                _(
                    "This invoice line bills a 3PL contract line: its link "
                    "cannot change before the Resp. Admin and DG approval of "
                    "its invoice."
                )
            )
        # Checked before anything is written, on the invoice the lines leave
        # and on the one they join (a link or a set from another invoice).
        # Never a grant: an edited label needs no resynchronisation.
        Move = self.env["account.move"]
        # sudo: who edits the line does not necessarily read its invoice.
        source = self.sudo().move_id.with_env(self.env)
        destination = Move.browse(vals.get("move_id") or [])
        if (source | destination)._wms_locked_month_end_drafts():
            locked = {
                name
                for name, value in vals.items()
                if name not in _DRAFT_LINE_EDITABLE_FIELDS
                # Odoo's synchronisation resets its dirty flags by a write.
                and (value or self._wms_is_stored_write(name))
            }
            if locked:
                raise UserError(
                    _(
                        "This 3PL invoice line is computed by the month-end billing: "
                        "%(fields)s cannot be changed by hand. Cancel the invoice "
                        "and bill the month again.",
                        fields=", ".join(sorted(locked)),
                    )
                )
        with _credit_cap_guard(source | destination.sudo()):
            res = super().write(vals)
            if {"contract_line_id", "move_id"}.intersection(vals):
                self.move_id._wms_mark_needs_approval()
        return res

    @api.model
    def _wms_is_stored_write(self, name):
        """Whether writing field ``name`` changes the database. Odoo's
        synchronisation state (``*_dirty``, ``*_needed``) is computed, neither
        stored nor inverted: it only lives in the cache."""
        field = self._fields.get(name)
        return not field or field.store or bool(field.inverse)

    def _wms_check_posted_amounts_unchanged(self, vals):
        """What the credit cap reads of a line (``_POSTED_AMOUNT_FIELDS``)
        does not change on a posted move of a 3PL reversal tree, nor does a
        line join one.

        Odoo refuses a change of the lines through the posted move, but not a
        write on a line itself, nor one with ``skip_readonly_check``. Refused
        for everyone, the superuser and the billing included
        (``_wms_check_3pl_tree_kept``); a value written unchanged passes, as
        Odoo writes some of them again when it posts.
        """
        touched = _POSTED_AMOUNT_FIELDS & vals.keys()
        if not touched:
            return
        Move = self.env["account.move"]
        # sudo: the credited invoice counts whoever may read it.
        lines = self.sudo()
        posted = lines.move_id._wms_posted_3pl_tree_moves()
        # A cost of goods sold line that stays one, on its move, is outside
        # the totals the cap reads; Odoo synchronises its amounts once it
        # adds it. Leaving a posted entry is a change of that entry.
        stays_cogs = vals.get("display_type", "cogs") == "cogs" and "move_id" not in vals
        changed = {
            name
            for line in lines.filtered(
                lambda line: line.move_id in posted
                and not (stays_cogs and line.display_type == "cogs")
            )
            for name in touched
            if Move._field_will_change(line, vals, name)
        }
        destination = Move.sudo().browse(vals.get("move_id") or [])
        if destination._wms_posted_3pl_tree_moves() and any(
            line.move_id != destination for line in lines
        ):
            posted = destination | posted
            changed.add("move_id")
        if changed:
            raise UserError(
                _(
                    "The amounts of the posted 3PL entry %(move)s cannot change: "
                    "%(fields)s.",
                    move=posted[:1].display_name,
                    fields=", ".join(sorted(changed)),
                )
            )

    def _wms_unapproved_billing_lines(self):
        """The lines billing a ``wms_*`` contract line on an invoice not yet
        approved."""
        if self.env.su or has_evidence_write_capability(self):
            return self.browse()
        # sudo: who edits the line does not necessarily read the contracts.
        return self.sudo().filtered(
            lambda line: line.contract_line_id.qty_type in WMS_QTY_TYPE_KEYS
            # Annulée aussi : remise en brouillon, elle se comptabiliserait.
            and line.parent_state != "posted"
            and line.move_id.x_wms_validation_state != "invoiced"
        )

    def _wms_unlinks_unapproved_billing(self, contract_line_id):
        """Would the write move a line off its ``wms_*`` contract line before
        its invoice is approved?"""
        return any(
            line.contract_line_id.id != contract_line_id
            for line in self._wms_unapproved_billing_lines()
        )

    def _wms_bills_services(self):
        """Une de ces lignes, d'une facture non annulée, porte-t-elle des
        prestations ? La changer ou la supprimer laisserait des prestations
        liées sans facture qui les facture : seule l'annulation les rend."""
        if has_evidence_write_capability(self):
            return False
        standing = self.filtered(lambda line: line.parent_state != "cancel")
        # sudo : l'existence d'un lien suffit, quels que soient les droits sur
        # les prestations.
        return bool(
            standing
            and self.env["wms.service.event"]
            .sudo()
            .search_count([("invoice_line_id", "in", standing.ids)], limit=1)
        )

    def unlink(self):
        if self._wms_financial_evidence_moves():
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _(
                    "This invoice line cannot be deleted because its invoice "
                    "is immutable financial evidence."
                )
            )
        if self._wms_bills_services():
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _(
                    "This invoice line billed services: cancel its invoice "
                    "before deleting it."
                )
            )
        # sudo: who deletes the line does not necessarily read its invoice.
        moves = self.sudo().move_id
        moves._wms_check_posted_3pl_lines_kept(_("deleted"))
        if (
            self.env.context.get("_wms_move_unlink") is not _MOVE_UNLINK_TOKEN
            # sudo: who deletes the line does not necessarily read its invoice.
            and self.sudo().move_id.with_env(self.env)._wms_locked_month_end_drafts()
        ):
            # Refused before the access check, which @api.ondelete would follow.
            # pylint: disable-next=no-raise-unlink
            raise UserError(
                _(
                    "This 3PL invoice line is computed by the month-end billing: "
                    "it cannot be deleted by hand. Cancel the invoice and bill "
                    "the month again."
                )
            )
        # A deleted 3PL line leaves its invoice gated: x_wms_needs_approval
        # is sticky.
        with _credit_cap_guard(moves):
            return super().unlink()


class AccountMoveReversal(models.TransientModel):
    _inherit = "account.move.reversal"

    def reverse_moves(self, is_modify=False):
        """"Reverse and create invoice" is the DG's, whatever the reversal
        date: with a future date, Odoo does not cancel the invoice at once
        (``cancel`` false), yet still creates its replacement."""
        if is_modify:
            self.move_ids._wms_check_dg_replaces()
        return super().reverse_moves(is_modify=is_modify)
