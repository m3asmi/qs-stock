# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Condition de paiement d'une facture 3PL de fin de mois.

Un contrat créé sans le formulaire (import, données, API) ne porte pas de
condition de paiement : la facture prend alors celle du client, comme toute
facture client d'Odoo, et non une échéance immédiate.
"""

import datetime

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase


@tagged("post_install", "-at_install")
class TestWmsInvoicePaymentTerm(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.term_30 = cls.env.ref("account.account_payment_term_30days")
        cls.owner.property_payment_term_id = cls.term_30

    def _month_end_invoice(self):
        self._validate_and_confirm()
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

    def test_contract_without_term_bills_the_customer_term(self):
        self.assertFalse(self.contract.payment_term_id)

        move = self._month_end_invoice()

        self.assertEqual(move.invoice_payment_term_id, self.term_30)
        self.assertEqual(move.invoice_date, self.period_end)
        self.assertEqual(
            move.invoice_date_due, self.period_end + datetime.timedelta(days=30)
        )

    def test_contract_term_wins_over_the_customer_term(self):
        immediate = self.env.ref("account.account_payment_term_immediate")
        self.contract.payment_term_id = immediate

        move = self._month_end_invoice()

        self.assertEqual(move.invoice_payment_term_id, immediate)
        self.assertEqual(move.invoice_date_due, self.period_end)

    # ── an invoice already billed keeps its own term ───────────────────

    def _invoice_billed_before_the_customer_term_changed(self):
        """Billed while the customer had no term, approved, then the customer
        moves to 30 days: the invoice keeps its immediate due date."""
        self.owner.property_payment_term_id = False
        invoice = self._month_end_invoice()
        self.assertFalse(invoice.invoice_payment_term_id)
        invoice.action_wms_invoice_validate()
        invoice.action_wms_invoice_confirm()
        self.assertEqual(invoice.state, "posted")
        self.owner.property_payment_term_id = self.term_30
        return invoice

    def test_reverse_and_replace_keeps_the_term_of_the_replaced_invoice(self):
        invoice = self._invoice_billed_before_the_customer_term_changed()

        # "Reverse and create invoice", by the DG: _reverse_moves(cancel=True).
        wizard = (
            invoice.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"reason": "Correction", "journal_id": invoice.journal_id.id})
        )
        wizard.modify_moves()
        replacement = wizard.new_move_ids

        self.assertEqual(len(replacement), 1)
        self.assertEqual(replacement.x_wms_contract_id, self.contract)
        self.assertEqual(replacement.x_wms_period_end, self.period_end)
        self.assertFalse(replacement.invoice_payment_term_id)

    def test_a_replacement_with_another_term_is_refused(self):
        """A create taken for the replacement of a reversed invoice keeps the
        term of that invoice: the customer's new term is refused, although it
        is the one the contract bills today."""
        invoice = self._invoice_billed_before_the_customer_term_changed()
        invoice._reverse_moves(cancel=True)
        Move = self.env["account.move"]
        vals = invoice.with_context(include_business_fields=True).copy_data()[0]
        self.assertFalse(vals["invoice_payment_term_id"])
        vals["invoice_payment_term_id"] = self.term_30.id
        self.assertTrue(Move._wms_is_replacement_values(vals))

        with self.assertRaisesRegex(UserError, "payment term must match"):
            Move.create(vals)

    def test_replayed_month_accepts_the_invoice_with_its_own_term(self):
        invoice = self._invoice_billed_before_the_customer_term_changed()
        Contract = self.env["contract.contract"]

        invoice._wms_validate_canonical_billing_move(
            self.contract, self.period_start, self.period_end
        )
        # The month replayed: its invoice exists, so it is checked, not redone.
        self.assertIsNone(
            Contract._wms_bill_contract_month(
                self.contract, self.period_start, self.period_end
            )
        )

        self.assertEqual(
            self.env["account.move"].search(
                [
                    ("x_wms_contract_id", "=", self.contract.id),
                    ("move_type", "=", "out_invoice"),
                ]
            ),
            invoice,
        )
        self.assertFalse(invoice.invoice_payment_term_id)

    def test_a_new_invoice_with_another_term_is_refused(self):
        self._validate_and_confirm()
        Contract = self.env["contract.contract"]
        vals = Contract._wms_invoice_values(
            self.contract, self.env.company, self.period_start, self.period_end
        )
        self.assertEqual(vals["invoice_payment_term_id"], self.term_30.id)
        vals["invoice_payment_term_id"] = self.env.ref(
            "account.account_payment_term_immediate"
        ).id

        with self.assertRaisesRegex(UserError, "payment term"):
            Contract._wms_create_billing_move(vals)
