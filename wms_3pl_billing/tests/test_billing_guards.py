# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Each billing guard on its own.

The probes of 16 October 2026 neutralised the billing guards one by one;
seven were not noticed, because another defence refused the same scenario
first. Each test below reaches its guard where no other defence stands, and
checks the guard's own message: removed, the guard turns the test red.
"""
import datetime

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase
from .test_pallet_valuation import TestWmsPalletValuationBase

JAN = (datetime.date(2026, 1, 1), datetime.date(2026, 1, 31))
FEB = datetime.date(2026, 2, 1)


@tagged("post_install", "-at_install")
class TestStorageBillingGuards(TestWmsInvoiceGenerationBase):
    def _generate(self):
        self._validate_and_confirm()
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

    def test_second_invoice_of_a_period_is_refused_before_the_database(self):
        """The month-end pipeline reads the existing invoice first, and the
        database index refuses a duplicate too: only a direct creation shows
        the refusal of ``account.move.create`` itself."""
        first = self._generate()
        vals = {
            **self.env["account.move"]._wms_expected_billing_identity(
                self.contract, self.period_end
            ),
            "x_wms_contract_id": self.contract.id,
            "x_wms_period_start": self.period_start,
            "x_wms_period_end": self.period_end,
            "invoice_line_ids": [
                Command.create(
                    {
                        "contract_line_id": self.line.id,
                        "product_id": self.product.id,
                        "name": "Duplicate storage",
                        "quantity": 1.0,
                        "price_unit": 10.0,
                    }
                )
            ],
        }

        with self.assertRaisesRegex(
            ValidationError, "Only one non-cancelled 3PL invoice"
        ):
            self.env["contract.contract"]._wms_create_billing_move(vals)
        self.assertEqual(
            self.env["account.move"].search(
                [("x_wms_contract_id", "=", self.contract.id)]
            ),
            first,
        )

    def test_frozen_basis_is_never_linked_again(self):
        """Remeasuring a billed period returns its frozen rows untouched, so
        the freeze is called on them again only directly."""
        move = self._generate()
        storage_line = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == self.line
        )
        rows = self.env["wms.billing.stock.basis"].search(
            [
                ("contract_id", "=", self.contract.id),
                ("period_start", "=", self.period_start),
            ]
        )
        self.assertEqual(rows.invoice_line_id, storage_line)

        with self.assertRaisesRegex(UserError, "déjà rattachée à une facture émise"):
            self.env["wms.billing.stock.basis"]._wms_freeze_to_invoice_line(
                rows, storage_line
            )

    def test_posting_refusal_names_a_draft_invoice(self):
        """A draft has no number yet: the refusal names it by its display
        name, never ``False``."""
        move = self._generate()
        self.assertTrue(move.x_wms_needs_approval)
        with self.assertRaises(UserError) as caught:
            move.action_post()
        message = str(caught.exception)
        self.assertIn("cannot be posted", message)
        self.assertIn(move.display_name, message)
        self.assertNotIn("False", message)

    def test_reset_to_draft_button_hidden_where_the_server_refuses_it(self):
        """A posted 3PL invoice and its posted credit note hide the button the
        server would refuse; an ordinary posted invoice keeps it."""
        invoice = self._generate()
        invoice.action_wms_invoice_validate()
        invoice.action_wms_invoice_confirm()
        refund = invoice._reverse_moves()
        # Its lines bill 3PL contract lines: the credit note is approved too.
        refund.action_wms_invoice_validate()
        refund.action_wms_invoice_confirm()
        ordinary = self.init_invoice(
            "out_invoice", partner=self.partner_a, products=self.product_a, post=True
        )
        self.assertEqual(
            (invoice.state, refund.state, ordinary.state), ("posted",) * 3
        )
        self.assertFalse(invoice.show_reset_to_draft_button)
        self.assertFalse(refund.show_reset_to_draft_button)
        self.assertTrue(ordinary.show_reset_to_draft_button)
        # Hidden is not the guard: the server still refuses.
        with self.assertRaisesRegex(UserError, "cannot be reset to draft"):
            invoice.button_draft()


@tagged("post_install", "-at_install")
class TestRiskCoverageBillingGuards(TestWmsPalletValuationBase):
    def test_evidence_invoice_refuses_its_lifecycle_in_its_own_words(self):
        """Cancelling goes through ``write(state)``, which the field lock also
        refuses: only the lifecycle guard's own message tells them apart.
        Posted: a never-posted draft is cancelled with its evidence released."""
        _pallet, move, _line = self._invoice_risk_pallet()
        move.action_wms_invoice_validate()
        move.action_wms_invoice_confirm()
        self.assertEqual(move.state, "posted")
        for operation, action in (
            ("cancelled", move.button_cancel),
            ("reset to draft", move.button_draft),
            ("deleted", move.unlink),
        ):
            with (
                self.subTest(operation=operation),
                self.assertRaisesRegex(
                    UserError,
                    "cannot be %s because it is immutable financial evidence"
                    % operation,
                ),
            ):
                action()
        self.assertEqual(move.state, "posted")

    def test_evidence_invoice_locks_fields_no_other_guard_covers(self):
        """``ref`` and ``payment_reference`` are neither 3PL identity nor
        line fields: the move's field lock alone refuses them."""
        _pallet, move, _line = self._invoice_risk_pallet()
        for field_name in ("ref", "payment_reference"):
            with (
                self.subTest(field=field_name),
                self.assertRaisesRegex(
                    UserError,
                    "This invoice is immutable financial evidence: %s" % field_name,
                ),
            ):
                move.write({field_name: "Changed"})
        self.assertFalse(move.ref)

    def test_a_covered_pallet_is_not_counted_again_in_its_month(self):
        """The pipeline never measures a billed month twice: only a direct
        measure shows that a covered pallet is left out."""
        pallet, _move, linked_line = self._invoice_risk_pallet()
        self.assertTrue(pallet.risk_coverage_invoiced)
        contract_line = linked_line.contract_line_id
        tariff = contract_line._get_tariff_config(JAN[0])

        self.assertEqual(contract_line._qty_insurance(tariff, *JAN), 0.0)

    def test_late_pallet_of_a_month_without_coverage_tariff_is_not_billed(self):
        """The first validated version applies since always, so a month
        without a coverage tariff exists only with a version created dated:
        the superuser, as an import does."""
        self.env["wms.tariff.config"].sudo().create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "insurance",
                "rate_insurance": 0.17,
                "validation_state": "validated",
                "effective_month": FEB,
            }
        )
        contract_line = self._insurance_line(date_start=JAN[0])
        january = self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )
        self.assertFalse(contract_line._get_tariff_config(JAN[0]))
        self.assertTrue(contract_line._get_tariff_config(FEB))

        self.assertEqual(contract_line._wms_late_months(FEB), [])
        self.assertFalse(january.risk_coverage_invoiced)
