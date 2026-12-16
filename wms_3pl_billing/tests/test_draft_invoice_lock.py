# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The billed quantities and prices of a draft 3PL invoice come from the
month-end billing and its frozen evidence: nobody changes them by hand before
the approval. A correction goes through cancelling the invoice, which gives its
evidence back, and billing the month again (probe scenarios G04, G05, D03, D11).
"""
import copy
import datetime

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common_invoice_generation import TestWmsInvoiceGenerationBase
from .common_received_pallets import create_received_pallets


class DraftInvoiceCase(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.billing_user = new_test_user(
            cls.env,
            login="draft_lock_billing",
            groups="base.group_user,account.group_account_manager,"
            "wms_3pl_billing.group_resp_admin,wms_3pl_billing.group_dg",
            company_id=cls.env.company.id,
        )

    def _generate(self):
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )


@tagged("post_install", "-at_install")
class TestDraftInvoiceLock(DraftInvoiceCase):
    def setUp(self):
        super().setUp()
        self._validate_and_confirm()
        self.move = self._generate()
        self.storage = self.move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == self.line
        )
        self.assertEqual((self.storage.quantity, self.storage.price_unit), (21.0, 10.0))

    def test_storage_quantity_and_price_cannot_be_changed_by_hand(self):
        """Doubling the storage quantity of the draft then approving it billed
        twice the frozen basis (probe G04): refused, by line and by form."""
        line = self.storage.with_user(self.billing_user)
        move = self.move.with_user(self.billing_user)
        for vals in ({"quantity": 42.0}, {"price_unit": 20.0}, {"discount": 50.0}):
            with self.subTest(vals=vals):
                with self.assertRaisesRegex(UserError, "month-end billing"):
                    line.write(vals)
                with self.assertRaisesRegex(UserError, "month-end billing"):
                    move.write({"invoice_line_ids": [Command.update(line.id, vals)]})
        self.assertEqual((self.storage.quantity, self.storage.price_unit), (21.0, 10.0))

        move.action_wms_invoice_validate()
        move.action_wms_invoice_confirm()
        self.assertEqual(self.move.state, "posted")
        self.assertAlmostEqual(self.move.amount_untaxed, 210.0, places=2)

    def test_retyping_the_contract_line_does_not_unlock_the_draft(self):
        """The lock follows the invoice's 3PL identity and the line's contract
        line, never the contract line's current type."""
        self.line.qty_type = "fixed"
        line = self.storage.with_user(self.billing_user)
        for vals in ({"quantity": 42.0}, {"contract_line_id": False}):
            with self.subTest(vals=vals):
                with self.assertRaisesRegex(UserError, "month-end billing"):
                    line.write(vals)
        with self.assertRaisesRegex(UserError, "month-end billing"):
            line.unlink()
        self.assertEqual(
            (self.storage.quantity, self.storage.contract_line_id), (21.0, self.line)
        )

    def test_billed_contract_line_cannot_be_deleted(self):
        """Its deletion would unlink the invoice line and lift the lock."""
        with self.assertRaisesRegex(UserError, "has billed"):
            self.line.with_user(self.billing_user).unlink()
        # Nor with its contract, whose lines go by SQL cascade.
        with self.assertRaisesRegex(UserError, "has billed"):
            self.line.contract_id.with_user(self.billing_user).unlink()
        self.assertEqual(self.storage.contract_line_id, self.line)

    def test_label_of_a_billed_line_stays_editable(self):
        """Only what changes the billed amount is locked."""
        self.storage.with_user(self.billing_user).write({"name": "Entreposage mai"})
        self.assertEqual(self.storage.name, "Entreposage mai")

    def test_3pl_lines_cannot_be_added_or_deleted_by_hand(self):
        move = self.move.with_user(self.billing_user)
        with self.assertRaisesRegex(UserError, "month-end billing"):
            move.write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "quantity": 21.0,
                                "price_unit": 10.0,
                                "contract_line_id": self.line.id,
                            }
                        )
                    ]
                }
            )
        # Nor through a context default, which Odoo applies after the check.
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.env["account.move.line"].with_user(self.billing_user).with_context(
                default_contract_line_id=self.line.id
            ).create(
                {
                    "move_id": self.move.id,
                    "product_id": self.product.id,
                    "quantity": 21.0,
                    "price_unit": 10.0,
                }
            )
        # The display type: Odoo recomputes the quantity of a line it retypes.
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.storage.with_user(self.billing_user).with_context(
                skip_invoice_sync=True, skip_invoice_line_sync=True
            ).write({"display_type": "cogs"})
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.storage.with_user(self.billing_user).unlink()
        with self.assertRaisesRegex(UserError, "month-end billing"):
            move.write({"invoice_line_ids": [Command.delete(self.storage.id)]})
        self.assertEqual(self.move.invoice_line_ids, self.storage)

        # The whole draft, without evidence, is still deleted as before.
        move.unlink()
        self.assertFalse(self.move.exists())

    def test_3pl_lines_cannot_be_moved_or_attached_by_hand(self):
        """A generated line does not leave its invoice, no line enters it, and
        a line typed by hand does not get a contract line afterwards."""
        Move = self.env["account.move"].with_user(self.billing_user)
        other = Move.create(
            {
                "move_type": "out_invoice",
                "partner_id": self.owner.id,
                "invoice_line_ids": [
                    Command.create(
                        {"product_id": self.product.id, "quantity": 1.0, "price_unit": 5.0}
                    )
                ],
            }
        )
        stranger = other.invoice_line_ids
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.storage.with_user(self.billing_user).write({"move_id": other.id})
        with self.assertRaisesRegex(UserError, "month-end billing"):
            stranger.write({"move_id": self.move.id})

        self.move.with_user(self.billing_user).write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {"product_id": self.product.id, "quantity": 1.0, "price_unit": 5.0}
                    )
                ]
            }
        )
        typed = self.move.invoice_line_ids - self.storage
        self.assertEqual(len(typed), 1)
        with self.assertRaisesRegex(UserError, "month-end billing"):
            typed.with_user(self.billing_user).write({"contract_line_id": self.line.id})
        self.assertFalse(typed.contract_line_id)
        self.assertEqual(self.storage.move_id, self.move)
        self.assertEqual(stranger.move_id, other)


@tagged("post_install", "-at_install")
class TestDraftInvoiceAmountLock(DraftInvoiceCase):
    """The taxes, the fiscal position and the cash rounding of a month-end
    draft make its billed total as much as its quantities and prices: an
    accountant without any 3PL group changed them, and the approval posted the
    edited total (probe L11 to L13, L21 to L23)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.accountant = new_test_user(
            cls.env,
            login="draft_lock_accountant",
            groups="base.group_user,account.group_account_manager",
            company_id=cls.env.company.id,
        )
        cls.invoicer = new_test_user(
            cls.env,
            login="draft_lock_invoicer",
            groups="base.group_user,account.group_account_invoice",
            company_id=cls.env.company.id,
        )
        cls.fiscal_position = cls.env["account.fiscal.position"].create(
            {"name": "Draft lock exempt"}
        )
        cls.zero_tax = cls.tax_sale_a.copy({"name": "Draft lock 0 %", "amount": 0.0})
        cls.zero_tax.write(
            {
                "fiscal_position_ids": [Command.set(cls.fiscal_position.ids)],
                "original_tax_ids": [Command.set(cls.tax_sale_a.ids)],
            }
        )
        cls.cash_rounding = cls.env["account.cash.rounding"].create(
            {
                "name": "Draft lock 100",
                "rounding": 100.0,
                "strategy": "add_invoice_line",
                "profit_account_id": cls.company_data["default_account_revenue"].id,
                "loss_account_id": cls.company_data["default_account_expense"].id,
                "rounding_method": "UP",
            }
        )

    def setUp(self):
        super().setUp()
        self._validate_and_confirm()
        self.move = self._generate()
        self.storage = self.move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == self.line
        )
        self.total = self.move.amount_total
        self.assertGreater(self.total, self.move.amount_untaxed)

    def _approve(self, move):
        move.with_user(self.billing_user).action_wms_invoice_validate()
        move.with_user(self.billing_user).action_wms_invoice_confirm()
        self.assertEqual(move.state, "posted")

    def test_taxes_cannot_be_changed_by_hand(self):
        taxes = self.storage.tax_ids
        vals = {"tax_ids": [Command.set(self.zero_tax.ids)]}
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.storage.with_user(self.accountant).write(vals)
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.move.with_user(self.accountant).write(
                {"invoice_line_ids": [Command.update(self.storage.id, vals)]}
            )
        self.assertEqual(self.storage.tax_ids, taxes)
        self._approve(self.move)
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)

    def test_fiscal_position_and_cash_rounding_cannot_be_changed_by_hand(self):
        fiscal_position = self.move.fiscal_position_id
        for vals in (
            {"fiscal_position_id": self.fiscal_position.id},
            {"invoice_cash_rounding_id": self.cash_rounding.id},
        ):
            with self.subTest(vals=vals):
                with self.assertRaisesRegex(UserError, "month-end billing"):
                    self.move.with_user(self.accountant).write(vals)
        # Nor is a tax amount adjusted by hand, which rewrites the tax lines.
        tax_totals = copy.deepcopy(self.move.tax_totals)
        tax_group = tax_totals["subtotals"][0]["tax_groups"][0]
        tax_group["tax_amount_currency"] += 10.0
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.move.with_user(self.accountant).write({"tax_totals": tax_totals})
        # Nor is the tax journal line itself, which has no contract line.
        tax_line = self.move.line_ids.filtered(lambda line: line.display_type == "tax")
        self.assertTrue(tax_line)
        with self.assertRaisesRegex(UserError, "month-end billing"):
            tax_line[0].with_user(self.accountant).write(
                {"amount_currency": tax_line[0].amount_currency - 10.0}
            )
        # Nor are the taxes recomputed from the fiscal position by its button.
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.move.with_user(self.billing_user).action_update_fpos_values()
        self.assertEqual(self.move.fiscal_position_id, fiscal_position)
        self.assertFalse(self.move.invoice_cash_rounding_id)
        self._approve(self.move)
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)

    def test_tax_lines_cannot_be_changed_through_the_invoice(self):
        """Through the invoice's own write too, its tax lines keep their
        amount and their account: an invoicing user raised the total of a
        draft by 10 and an accountant moved its VAT to an income account, and
        the approval posted both (probe P199)."""
        invoicer = self.invoicer
        tax_line = self.move.line_ids.filtered(lambda line: line.display_type == "tax")[:1]
        self.assertTrue(tax_line)
        tax_account = tax_line.account_id
        income = self.company_data["default_account_revenue"]
        amount = {"amount_currency": tax_line.amount_currency - 10.0}
        for user in (invoicer, self.accountant):
            for field_name in ("line_ids", "invoice_line_ids"):
                with self.subTest(user=user.login, field=field_name):
                    with self.assertRaisesRegex(UserError, "month-end billing"):
                        self.move.with_user(user).write(
                            {field_name: [Command.update(tax_line.id, amount)]}
                        )
        with self.assertRaisesRegex(UserError, "month-end billing"):
            tax_line.with_user(self.accountant).write({"account_id": income.id})
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.move.with_user(self.accountant).write(
                {"line_ids": [Command.update(tax_line.id, {"account_id": income.id})]}
            )
        # Through another invoice's write: Odoo runs the command on the line
        # id it gets, whichever invoice holds it.
        other = self.env["account.move"].create(
            {"move_type": "out_invoice", "partner_id": self.move.partner_id.id}
        )
        with self.assertRaisesRegex(UserError, "month-end billing"):
            other.with_user(self.accountant).write(
                {"line_ids": [Command.update(tax_line.id, {"account_id": income.id})]}
            )
        # Taking the tax line out of the draft by a link, synchronisation off.
        unsynced = other.with_user(self.accountant).with_context(
            check_move_validity=False, skip_invoice_sync=True
        )
        with self.assertRaisesRegex(UserError, "month-end billing"):
            unsynced.write({"line_ids": [Command.link(tax_line.id)]})
        # Adding a line that the context makes a tax line.
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.move.with_user(self.accountant).with_context(
                default_display_type="tax",
                check_move_validity=False,
                skip_invoice_sync=True,
            ).write(
                {
                    "line_ids": [
                        Command.create(
                            {
                                "name": "Hand tax",
                                "account_id": income.id,
                                "tax_repartition_line_id": tax_line.tax_repartition_line_id.id,
                                "balance": -5.0,
                                "amount_currency": -5.0,
                            }
                        )
                    ]
                }
            )
        # A command nested in a new note line, reaching the tax line: refused,
        # by whichever guard meets it first.
        with self.assertRaises(UserError):
            self.move.with_user(self.accountant).with_context(
                skip_invoice_sync=True
            ).write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "display_type": "line_note",
                                "name": "Note",
                                "wms_regularisation_line_ids": [
                                    Command.update(tax_line.id, {"account_id": income.id})
                                ],
                            }
                        )
                    ]
                }
            )
        # The same, moving the tax amount and the receivable together.
        receivable = self.move.line_ids.filtered(
            lambda line: line.display_type == "payment_term"
        )[:1]
        with self.assertRaises(UserError):
            self.move.with_user(self.accountant).with_context(
                skip_invoice_sync=True, check_move_validity=False
            ).write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "display_type": "line_note",
                                "name": "Note",
                                "wms_regularisation_line_ids": [
                                    Command.update(
                                        tax_line.id,
                                        {
                                            "amount_currency": tax_line.amount_currency - 10.0,
                                            "balance": tax_line.balance - 10.0,
                                        },
                                    ),
                                    Command.update(
                                        receivable.id,
                                        {
                                            "amount_currency": receivable.amount_currency + 10.0,
                                            "balance": receivable.balance + 10.0,
                                        },
                                    ),
                                ],
                            }
                        )
                    ]
                }
            )
        # The same, nested in another invoice's write.
        with self.assertRaises(UserError):
            other.with_user(self.accountant).with_context(
                skip_invoice_sync=True, check_move_validity=False
            ).write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "display_type": "line_note",
                                "name": "Note",
                                "wms_regularisation_line_ids": [
                                    Command.update(
                                        tax_line.id,
                                        {
                                            "amount_currency": tax_line.amount_currency - 10.0,
                                            "balance": tax_line.balance - 10.0,
                                        },
                                    ),
                                    Command.update(
                                        receivable.id,
                                        {
                                            "amount_currency": receivable.amount_currency + 10.0,
                                            "balance": receivable.balance + 10.0,
                                        },
                                    ),
                                ],
                            }
                        )
                    ]
                }
            )
        self.assertEqual(tax_line.move_id, self.move)
        self.assertEqual(tax_line.account_id, tax_account)
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)
        self._approve(self.move)
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)
        self.assertEqual(
            self.move.line_ids.filtered(lambda line: line.display_type == "tax").account_id,
            tax_account,
        )

    def test_tax_lines_cannot_be_changed_line_by_line(self):
        """The lock sits on the lines themselves: written, created or deleted
        directly, or taken by another invoice's set, whatever the context."""
        tax_line = self.move.line_ids.filtered(lambda line: line.display_type == "tax")[:1]
        income = self.company_data["default_account_revenue"]
        other = self.env["account.move"].create(
            {"move_type": "out_invoice", "partner_id": self.move.partner_id.id}
        )
        unsynced = {
            "check_move_validity": False,
            "skip_invoice_sync": True,
            "dynamic_unlink": True,
        }
        hand_tax = {
            "move_id": self.move.id,
            "name": "Hand tax",
            "account_id": income.id,
            "tax_repartition_line_id": tax_line.tax_repartition_line_id.id,
            "balance": -5.0,
            "amount_currency": -5.0,
        }
        for user in (self.invoicer, self.accountant):
            Line = self.env["account.move.line"].with_user(user).with_context(**unsynced)
            line = tax_line.with_user(user).with_context(**unsynced)
            for vals in (
                {"amount_currency": tax_line.amount_currency - 10.0},
                {"account_id": income.id},
                {"move_id": other.id},
            ):
                with self.subTest(user=user.login, vals=vals):
                    with self.assertRaisesRegex(UserError, "month-end billing"):
                        line.write(vals)
            for vals in (dict(hand_tax, display_type="tax"), hand_tax):
                with self.subTest(user=user.login, create=vals):
                    with self.assertRaisesRegex(UserError, "month-end billing"):
                        Line.create([vals])
            with self.subTest(user=user.login, unlink=True):
                with self.assertRaisesRegex(UserError, "month-end billing"):
                    line.unlink()
            with self.subTest(user=user.login, set=True):
                with self.assertRaisesRegex(UserError, "month-end billing"):
                    other.with_user(user).with_context(**unsynced).write(
                        {"line_ids": [Command.set(tax_line.ids)]}
                    )
        self.assertEqual(tax_line.move_id, self.move)
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)

    def test_taxed_line_added_by_hand_resyncs_the_taxes(self):
        """A product line added by hand, through the invoice or directly, is
        billed with its taxes: Odoo rewrites the tax lines for it."""
        taxes = self.storage.tax_ids
        self.assertTrue(taxes)
        untaxed, tax = self.move.amount_untaxed, self.move.amount_tax
        self.move.with_user(self.invoicer).write(
            {
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "name": "Palette reconditionnée",
                            "quantity": 2.0,
                            "price_unit": 50.0,
                            "tax_ids": [Command.set(taxes.ids)],
                        }
                    )
                ]
            }
        )
        self.env["account.move.line"].with_user(self.accountant).create(
            [
                {
                    "move_id": self.move.id,
                    "product_id": self.product.id,
                    "quantity": 1.0,
                    "price_unit": 20.0,
                    "tax_ids": [Command.set(taxes.ids)],
                }
            ]
        )
        added = self.move.invoice_line_ids - self.storage
        self.assertEqual(len(added), 2)
        self.assertAlmostEqual(self.move.amount_untaxed, untaxed + 120.0, places=2)
        self.assertAlmostEqual(
            self.move.amount_tax,
            tax + sum(added.mapped("price_total")) - sum(added.mapped("price_subtotal")),
            places=2,
        )
        self.assertGreater(self.move.amount_tax, tax)
        tax_lines = self.move.line_ids.filtered(lambda line: line.display_type == "tax")
        self.assertAlmostEqual(
            -sum(tax_lines.mapped("amount_currency")), self.move.amount_tax, places=2
        )
        total = self.move.amount_total
        self._approve(self.move)
        self.assertAlmostEqual(self.move.amount_total, total, places=2)

    def test_label_and_header_stay_editable(self):
        """A label, through the invoice or not, and the reference, in one
        write or apart: nothing that sets the billed total."""
        self.move.with_user(self.invoicer).write(
            {"invoice_line_ids": [Command.update(self.storage.id, {"name": "Mai"})]}
        )
        self.assertEqual(self.storage.name, "Mai")
        self.move.with_user(self.accountant).write({"ref": "PO 42", "narration": "Merci"})
        self.assertEqual(self.move.ref, "PO 42")
        self.move.with_user(self.invoicer).write(
            {
                "ref": "PO 43",
                "invoice_line_ids": [Command.update(self.storage.id, {"name": "Juin"})],
            }
        )
        self.assertEqual((self.move.ref, self.storage.name), ("PO 43", "Juin"))
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)

    def test_label_edited_from_the_invoice_form_stays_editable(self):
        """Odoo 20's invoice form edits a description through ``label``, whose
        inverse writes ``name``: through the invoice or on the line, it changes
        no amount."""
        amounts = (self.storage.price_subtotal, self.move.amount_untaxed, self.total)
        self.move.with_user(self.invoicer).write(
            {"invoice_line_ids": [Command.update(self.storage.id, {"label": "Mai"})]}
        )
        self.assertEqual(self.storage.name, "Mai")
        self.storage.with_user(self.invoicer).write({"label": "Juin"})
        self.assertEqual(self.storage.name, "Juin")
        self.assertEqual(
            (self.storage.price_subtotal, self.move.amount_untaxed, self.move.amount_total),
            amounts,
        )

    def test_a_line_added_by_hand_only_picks_existing_taxes(self):
        """A nested update of a tax, carried by a line added by hand, would
        move the tax's account before the resynchronisation reads it."""
        tax = self.storage.tax_ids[:1]
        repartition = tax.invoice_repartition_line_ids.filtered(
            lambda line: line.repartition_type == "tax"
        )[:1]
        account = repartition.account_id
        income = self.company_data["default_account_revenue"]
        with self.assertRaises(UserError):
            self.move.with_user(self.accountant).write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "name": "Zero",
                                "quantity": 1.0,
                                "price_unit": 0.0,
                                "tax_ids": [
                                    Command.update(
                                        tax.id,
                                        {
                                            "invoice_repartition_line_ids": [
                                                Command.update(
                                                    repartition.id,
                                                    {"account_id": income.id},
                                                )
                                            ]
                                        },
                                    ),
                                    Command.set(tax.ids),
                                ],
                            }
                        )
                    ]
                }
            )
        self.assertEqual(repartition.account_id, account)

    def test_synchronisation_state_cannot_be_given_by_hand(self):
        """Odoo's resynchronisation reads what its dirty flags and needed
        values hold: given by hand with a label, or on a line added by hand,
        they would make it create a line whose nested command moves the tax
        to an income account (review of 2026-10-18)."""
        tax_line = self.move.line_ids.filtered(lambda line: line.display_type == "tax")[:1]
        tax_account = tax_line.account_id
        income = self.company_data["default_account_revenue"]
        crafted = {
            "discount_allocation_dirty": True,
            "discount_allocation_needed": [
                (
                    {
                        "move_id": self.move.id,
                        "account_id": income.id,
                        "currency_rate": self.storage.currency_rate,
                    },
                    {
                        "display_type": "discount",
                        "name": "Discount",
                        "amount_currency": 0.0,
                        "balance": 0.0,
                        "wms_regularisation_line_ids": [
                            Command.update(tax_line.id, {"account_id": income.id})
                        ],
                    },
                )
            ],
        }
        storage = self.storage.with_user(self.accountant)
        with self.assertRaisesRegex(UserError, "month-end billing"):
            storage.write(dict(crafted, name="Mai"))
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.move.with_user(self.accountant).write(
                {"invoice_line_ids": [Command.update(self.storage.id, dict(crafted, name="Mai"))]}
            )
        added = dict(
            crafted, product_id=self.product.id, quantity=1.0, price_unit=5.0
        )
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.move.with_user(self.accountant).write(
                {"invoice_line_ids": [Command.create(added)]}
            )
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.env["account.move.line"].with_user(self.accountant).create(
                [dict(added, move_id=self.move.id)]
            )
        self.assertEqual(tax_line.account_id, tax_account)
        self.assertEqual(self.move.invoice_line_ids, self.storage)
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)

    def test_addition_mixed_with_another_change_is_refused(self):
        """An addition goes alone: with an update, a label or a header change
        in the same write, the whole write is refused."""
        added = Command.create(
            {"product_id": self.product.id, "quantity": 1.0, "price_unit": 5.0}
        )
        for vals in (
            {"invoice_line_ids": [added, Command.update(self.storage.id, {"quantity": 42.0})]},
            {"invoice_line_ids": [added, Command.update(self.storage.id, {"name": "Mai"})]},
            {"invoice_line_ids": [added], "ref": "PO 42"},
        ):
            with self.subTest(vals=vals):
                with self.assertRaisesRegex(UserError, "month-end billing"):
                    self.move.with_user(self.invoicer).write(vals)
        self.assertEqual(self.move.invoice_line_ids, self.storage)
        self.assertEqual(self.storage.quantity, 21.0)
        self.assertAlmostEqual(self.move.amount_total, self.total, places=2)

    def test_replacement_draft_stays_editable(self):
        """The replacement of "Reverse and create invoice" is where the
        correction is made, before its approval."""
        self._approve(self.move)
        wizard = (
            self.env["account.move.reversal"]
            .with_user(self.billing_user)
            .with_context(active_model="account.move", active_ids=self.move.ids)
            .create({"reason": "Correction", "journal_id": self.move.journal_id.id})
        )
        wizard.modify_moves()
        replacement = wizard.new_move_ids.with_user(self.billing_user)
        self.assertEqual(replacement.x_wms_contract_id, self.contract)
        self.assertEqual(replacement.fiscal_position_id, self.move.fiscal_position_id)
        storage = replacement.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == self.line
        )
        self.assertEqual(storage.tax_ids, self.storage.tax_ids)
        # Its tax lines too, through the invoice.
        tax_line = replacement.line_ids.filtered(lambda line: line.display_type == "tax")[:1]
        self.assertTrue(tax_line)
        income = self.company_data["default_account_revenue"]
        replacement.write({"line_ids": [Command.update(tax_line.id, {"account_id": income.id})]})
        self.assertEqual(tax_line.account_id, income)
        replacement.write(
            {
                "fiscal_position_id": self.fiscal_position.id,
                "invoice_cash_rounding_id": self.cash_rounding.id,
            }
        )
        storage.write({"tax_ids": [Command.set(self.zero_tax.ids)]})
        replacement.action_update_fpos_values()
        self.assertEqual(storage.tax_ids, self.zero_tax)


@tagged("post_install", "-at_install")
class TestDraftInvoiceCancelRebuild(DraftInvoiceCase):
    """A draft carrying coverage cancels, gives back its evidence, and the
    month-end billing rebuilds it once, with the same amounts."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # Coverage is billed at the contract's rate, not the grid's.
        cls.contract.wms_risk_coverage_rate = 0.5
        cls.contract.action_wms_validate()
        Tariff = env["wms.tariff.config"]
        Tariff.create(
            [
                {
                    "contract_id": cls.contract.id,
                    "tariff_model": "handling",
                    "rate_handling_in": 3.0,
                    "rate_handling_out": 4.0,
                },
                {
                    "contract_id": cls.contract.id,
                    "tariff_model": "insurance",
                    "rate_insurance": 0.5,
                },
            ]
        ).action_validate()
        common = {
            "contract_id": cls.contract.id,
            "product_id": cls.product.id,
            "quantity": 1.0,
            "recurring_rule_type": "monthly",
            "recurring_interval": 1,
            "date_start": cls.period_start,
        }
        Line = env["contract.line"]
        cls.line_hand = Line.create(
            dict(common, name="HAND", qty_type="wms_handling", price_unit=1.0)
        )
        cls.line_risk = Line.create(
            dict(common, name="RISK", qty_type="wms_insurance", price_unit=1.0)
        )
        cls.catalog = env["wms.service.catalog"].create(
            {"name": "Filmage", "code": "FILM_DRAFT"}
        )
        cls.line_serv = Line.create(
            dict(
                common,
                name="SERV",
                qty_type="wms_service",
                price_unit=15.0,
                wms_service_catalog_id=cls.catalog.id,
            )
        )

    def setUp(self):
        super().setUp()
        received = datetime.datetime(2026, 5, 10, 10)
        self.covered = create_received_pallets(
            self.env["wms.pallet"],
            [
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "carton_qty": 1,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "reception_datetime": received,
                    "company_id": self.env.company.id,
                    "valuation_mode": "declared_value",
                    "declared_value": 1000.0,
                }
                for _ in range(2)
            ],
        )
        self._create_done_picking(
            self.env.company,
            self.owner,
            2.0,
            datetime.datetime(2026, 5, 12, 11),
            picking_code="incoming",
            pallet_count=2,
        )
        # Every pallet received in May carries a value: its coverage is billed.
        may = self.env["wms.pallet"].search(
            [
                ("owner_id", "=", self.owner.id),
                ("reception_datetime", ">=", datetime.datetime(2026, 5, 1)),
                ("valuation_mode", "!=", "declared_value"),
            ]
        )
        may.write({"valuation_mode": "declared_value"})
        may.write({"declared_value": 1000.0})
        self.event = self.env["wms.service.event"].create(
            {
                "catalog_id": self.catalog.id,
                "contract_id": self.contract.id,
                "date": datetime.date(2026, 5, 10),
                "quantity": 2.0,
            }
        )

    @staticmethod
    def _amounts(move):
        return sorted(
            (line.contract_line_id.qty_type, line.quantity, line.price_unit)
            for line in move.invoice_line_ids
        )

    def _risk_line(self, move):
        return move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == self.line_risk
        )

    def test_cancelled_draft_is_rebuilt_once_with_the_same_amounts(self):
        draft = self._generate()
        billed = self._amounts(draft)
        self.assertEqual(
            {qty_type for qty_type, _qty, _price in billed},
            {"wms_storage", "wms_handling", "wms_insurance", "wms_service"},
        )
        self.assertEqual(self.covered.risk_coverage_invoice_line_id, self._risk_line(draft))

        draft.with_user(self.billing_user).button_cancel()

        self.assertEqual(draft.state, "cancel")
        self.assertFalse(self.covered.risk_coverage_invoice_line_id)
        self.assertEqual(self.covered.mapped("risk_coverage_invoiced"), [False, False])
        rebuilt = self._generate()
        self.assertEqual(self._amounts(rebuilt), billed)
        self.assertEqual(self.covered.risk_coverage_invoice_line_id, self._risk_line(rebuilt))
        self.assertEqual(self.event.invoice_line_id.move_id, rebuilt)
        with self.assertRaises(ValidationError):
            self._generate()

        # Back in draft or posted, the cancelled invoice would bill its period
        # twice: neither by the button nor by writing its state.
        cancelled = draft.with_user(self.billing_user)
        for revive in (
            cancelled.button_draft,
            lambda: cancelled.write({"state": "draft"}),
            lambda: cancelled.write({"state": "posted"}),
        ):
            with self.assertRaisesRegex(UserError, "cannot come back"):
                revive()
        self.assertEqual(draft.state, "cancel")

    def test_retyped_cancelled_invoice_does_not_come_back_either(self):
        """The rule reads the 3PL identity, not the current type of what the
        invoice billed: retyping its coverage contract line changes nothing."""
        draft = self._generate()
        draft.with_user(self.billing_user).button_cancel()
        self.line_risk.qty_type = "fixed"
        with self.assertRaisesRegex(UserError, "cannot come back"):
            draft.with_user(self.billing_user).button_draft()
        self.assertEqual(draft.state, "cancel")

    def test_posted_invoice_with_coverage_is_never_cancelled(self):
        """Posted, it goes through a credit note: neither cancelled nor reset,
        its coverage stays billed."""
        move = self._generate()
        risk_line = self._risk_line(move)
        move.with_user(self.billing_user).action_wms_invoice_validate()
        move.with_user(self.billing_user).action_wms_invoice_confirm()
        self.assertEqual(move.state, "posted")

        for actor in (move.with_user(self.billing_user), move):
            with self.subTest(su=actor.env.su):
                with self.assertRaisesRegex(UserError, "immutable financial evidence"):
                    actor.button_cancel()
                with self.assertRaisesRegex(UserError, "immutable financial evidence"):
                    actor.button_draft()
        self.assertEqual(move.state, "posted")
        self.assertEqual(self.covered.risk_coverage_invoice_line_id, risk_line)
        self.assertEqual(self.covered.mapped("risk_coverage_invoiced"), [True, True])
