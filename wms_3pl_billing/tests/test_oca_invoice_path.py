# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The contract module's own invoicing never bills a 3PL contract: the
month-end run is its only generator, so a month is never billed twice and no
3PL invoice escapes the Resp. Admin and DG approval."""

import datetime

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase


@tagged("post_install", "-at_install")
class TestOcaInvoicePath(TestWmsInvoiceGenerationBase):
    def _storage_invoices(self):
        return self.env["account.move"].search(
            [
                ("move_type", "=", "out_invoice"),
                ("state", "!=", "cancel"),
                ("invoice_line_ids.contract_line_id", "=", self.line.id),
            ]
        )

    def _due_for_billed_month(self):
        """The storage line is due, for OCA, on the month the run bills."""
        period_start, period_end = self._billed_month_period()
        next_date = period_end + datetime.timedelta(days=1)
        self.line.write(
            {
                "recurring_invoicing_type": "post-paid",
                "date_start": period_start,
                "recurring_next_date": next_date,
            }
        )
        self.contract.action_wms_validate()
        self.assertEqual(self.contract.recurring_next_date, next_date)
        return next_date

    def test_create_invoices_refuses_a_contract_the_month_end_bills(self):
        next_date = self._due_for_billed_month()
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.contract.recurring_create_invoice()
        self.assertFalse(self._storage_invoices())
        self.assertEqual(self.line.recurring_next_date, next_date)

        result = self.env["contract.contract"].action_wms_billing_month_end()
        self.assertEqual(
            (result["created_count"], result["error_count"]), (1, 0), str(result)
        )
        invoice = self._storage_invoices()
        self.assertEqual(len(invoice), 1, "the month is billed once")
        self.assertEqual(invoice.x_wms_contract_id, self.contract)
        self.assertTrue(invoice.x_wms_needs_approval)
        self.assertEqual(invoice.invoice_line_ids.quantity, 21.0)

    def test_oca_cron_skips_a_3pl_contract_and_bills_the_others(self):
        next_date = self._due_for_billed_month()
        plain = self.env["contract.contract"].create(
            {
                "name": "QA plain contract",
                "partner_id": self.partner_a.id,
                "company_id": self.env.company.id,
                "contract_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "name": "Subscription",
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "recurring_rule_type": "monthly",
                            "recurring_interval": 1,
                            "date_start": next_date,
                            "recurring_next_date": next_date,
                        },
                    )
                ],
            }
        )

        self.env["contract.contract"].cron_recurring_create_invoice(next_date)

        self.assertFalse(self._storage_invoices())
        self.assertEqual(self.line.recurring_next_date, next_date)
        self.assertEqual(
            len(plain._get_related_invoices()), 1, "the other contracts are billed"
        )
