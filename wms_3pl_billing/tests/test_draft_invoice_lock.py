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
