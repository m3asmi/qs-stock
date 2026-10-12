# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The printed 3PL invoice carries what a 3PL client's paper invoice carries.

Client code, billing period, origin (contract type and temperature regime)
and the closing sentence with the amount in words; an invoice that no
contract generated prints as the standard Odoo invoice.
"""

import html

import lxml.html

from odoo.tests import tagged
from odoo.tools import format_date

from .common_invoice_generation import TestWmsInvoiceGenerationBase

CLOSING_SENTENCE = "This invoice is closed at the sum of:"


@tagged("post_install", "-at_install")
class TestWmsInvoicePrint(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner.wms_client_code = "CLI_022"
        cls.contract.wms_contract_type = "non_forfaitaire"
        # The regime is defined by wms_onssa_ma, which this module does not
        # depend on: exercised only where that module is installed.
        cls.negative_category = cls.env["wms.zone.category"]
        if "temperature_regime" in cls.env["wms.zone.category"]._fields:
            cls.negative_category = cls.env["wms.zone.category"].search(
                [("temperature_regime", "=", "negative")], limit=1
            )
            cls.contract.wms_allowed_category_ids = cls.negative_category

    def _render(self, move):
        content, _report_format = self.env["ir.actions.report"]._render_qweb_html(
            "account.account_invoices", move.ids
        )
        return html.unescape(content.decode())

    def _generate_invoice(self):
        self._validate_and_confirm()
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

    def test_generated_invoice_carries_its_contract_as_origin(self):
        move = self._generate_invoice()

        self.assertEqual(move.invoice_origin, self.contract.name)

    def test_3pl_invoice_prints_code_period_origin_and_amount_in_words(self):
        move = self._generate_invoice()
        lang = self.owner.lang

        content = self._render(move)

        self.assertIn("Client Code", content)
        self.assertIn("CLI_022", content)
        self.assertIn("Billing Period", content)
        self.assertIn(
            "From %s to %s"
            % (
                format_date(self.env, self.period_start, lang_code=lang),
                format_date(self.env, self.period_end, lang_code=lang),
            ),
            content,
        )
        self.assertIn("Origin", content)
        expected_origin = "Non forfaitaire"
        if self.negative_category:
            expected_origin += " — Negative"
        self.assertIn(expected_origin, content)
        words = move.with_context(lang=lang).amount_total_words
        self.assertTrue(words)
        paragraph = lxml.html.fromstring(content).xpath(
            "//p[@name='wms_amount_total_words']"
        )
        self.assertEqual(
            [" ".join(p.text_content().split()) for p in paragraph],
            ["%s %s" % (CLOSING_SENTENCE, words)],
        )

    def test_origin_keeps_the_contract_type_at_issue(self):
        """INV-110: a contract switched since does not relabel the invoice."""
        move = self._generate_invoice()
        self.contract.write(
            {
                "wms_contract_type": "forfaitaire",
                "wms_forfait_monthly_amount": 5000.0,
                "wms_forfait_overrun_tariff": 220.0,
            }
        )

        self.assertTrue(move._wms_print_origin().startswith("Non forfaitaire"))

    def test_amount_in_words_does_not_wait_for_the_company_flag(self):
        self.env.company.display_invoice_amount_total_words = False
        move = self._generate_invoice()

        content = self._render(move)

        self.assertIn(CLOSING_SENTENCE, content)
        self.assertNotIn("Total amount in words", content)

    def test_3pl_invoice_hides_the_standard_source_and_words_line(self):
        self.env.company.display_invoice_amount_total_words = True
        move = self._generate_invoice()

        content = self._render(move)

        self.assertNotIn('name="origin"', content)
        self.assertNotIn("Total amount in words", content)

    def test_other_invoice_prints_as_standard(self):
        self.env.company.display_invoice_amount_total_words = True
        move = self.init_invoice(
            "out_invoice", partner=self.owner, amounts=[100.0], post=True
        )

        content = self._render(move)

        self.assertNotIn("CLI_022", content)
        self.assertNotIn("Billing Period", content)
        self.assertNotIn("Non forfaitaire", content)
        self.assertNotIn(CLOSING_SENTENCE, content)
        self.assertIn("Total amount in words", content)
