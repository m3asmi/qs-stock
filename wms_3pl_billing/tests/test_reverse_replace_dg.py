# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Only the Billing DG runs "Reverse and create invoice" on an approved 3PL
invoice, whatever the reversal date.

With a future date, Odoo's wizard does not cancel the invoice at once (its
credit note waits for that date, ``auto_post`` 'at_date'), yet it still
creates the replacement draft: the refusal must hold there too. A plain
"Reverse" stays open to the other billing users.
"""
import datetime

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase

DG_ONLY = "Only users in the Billing DG group can reverse and replace a 3PL invoice."
FORGED = "3PL invoice identity cannot be forged directly."


@tagged("post_install", "-at_install")
class TestReverseReplaceDg(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cls.finance = new_test_user(
            cls.env,
            login="reverse_replace_finance",
            groups="base.group_user,wms_security.group_finance,"
            "account.group_account_manager",
            company_id=company.id,
        )
        cls.dg = new_test_user(
            cls.env,
            login="reverse_replace_dg",
            groups="base.group_user,wms_3pl_billing.group_dg,"
            "account.group_account_manager",
            company_id=company.id,
        )

    def _approved_invoice(self):
        self._validate_and_confirm()
        invoice = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        invoice.action_wms_invoice_validate()
        invoice.action_wms_invoice_confirm()
        self.assertEqual(invoice.state, "posted")
        self.assertTrue(invoice.x_wms_needs_approval)
        return invoice

    def _wizard(self, invoice, user, date=None):
        values = {"reason": "Correction", "journal_id": invoice.journal_id.id}
        if date:
            values["date"] = date
        return (
            self.env["account.move.reversal"]
            .with_user(user)
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create(values)
        )

    def _future(self):
        return fields.Date.context_today(self.env.user) + datetime.timedelta(days=10)

    def _owner_moves(self):
        return self.env["account.move"].search([("partner_id", "=", self.owner.id)])

    def _assert_refused(self, invoice, date=None):
        before = self._owner_moves()
        wizard = self._wizard(invoice, self.finance, date)
        with self.assertRaisesRegex(UserError, DG_ONLY):
            wizard.modify_moves()
        self.assertEqual(self._owner_moves(), before)
        self.assertFalse(invoice.reversal_move_ids)
        self.assertEqual(invoice.state, "posted")

    def test_non_dg_reverse_and_create_with_a_future_date_is_refused(self):
        self._assert_refused(self._approved_invoice(), self._future())

    def test_dg_reverse_and_create_with_a_future_date_is_still_refused(self):
        """The DG passes the DG check, but with a future date the credit note
        stays a draft until that date: the invoice is not fully reversed yet,
        so its replacement is refused by the identity guard, as before."""
        invoice = self._approved_invoice()
        before = self._owner_moves()
        wizard = self._wizard(invoice, self.dg, self._future())
        with self.assertRaisesRegex(UserError, FORGED):
            wizard.modify_moves()
        self.assertEqual(self._owner_moves(), before)
        self.assertFalse(invoice.reversal_move_ids)

    def test_non_dg_reverse_and_create_today_is_still_refused(self):
        self._assert_refused(self._approved_invoice())

    def test_non_dg_plain_reverse_still_succeeds(self):
        invoice = self._approved_invoice()
        wizard = self._wizard(invoice, self.finance)
        wizard.refund_moves()
        refund = wizard.new_move_ids
        self.assertEqual(len(refund), 1)
        self.assertEqual(refund.move_type, "out_refund")
        self.assertEqual(refund.reversed_entry_id, invoice)

    def test_non_dg_reverse_and_create_after_a_full_credit_is_refused(self):
        """Fully credited by a posted plain credit note, the invoice already
        counts as reversed: with a future date, nothing but the DG check stops
        a non-DG user from creating its replacement."""
        invoice = self._approved_invoice()
        refund = invoice._reverse_moves()
        refund.action_wms_invoice_validate()
        refund.action_wms_invoice_confirm()
        self.assertEqual(refund.state, "posted")
        self.assertTrue(invoice._wms_is_fully_reversed())
        before = self._owner_moves()
        wizard = self._wizard(invoice, self.finance, self._future())
        with self.assertRaisesRegex(UserError, DG_ONLY):
            wizard.modify_moves()
        self.assertEqual(self._owner_moves(), before)
        self.assertEqual(invoice.reversal_move_ids, refund)
