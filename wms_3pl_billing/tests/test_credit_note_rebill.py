# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Corriger un mois facturé : « Extourner et créer une facture » ; les avoirs
d'une facture 3PL ne dépassent jamais son total.

Scénarios repris des sondes de la facturation 3PL (défauts 1 et 6). Un avoir
simple, total ou partiel, est une réduction voulue : rien ne le refacture.
La correction passe par l'extourne avec facture de remplacement : un avoir
total, et un brouillon de la même période qui garde l'identité 3PL et passe
par l'approbation Resp. Admin / DG. Avant le correctif, ce chemin échouait et
deux avoirs cumulés créditaient le client une fois et demie.
"""
import datetime

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import new_test_user, tagged

from odoo.addons.wms_3pl_billing.models._evidence_capability import (
    with_evidence_write_capability,
)

from .common_invoice_generation import TestWmsInvoiceGenerationBase

MAY = datetime.date(2026, 5, 1)
JUNE = (datetime.date(2026, 6, 1), datetime.date(2026, 6, 30))
SERVICE_PRICE = 15.0


@tagged("post_install", "-at_install")
class TestCreditNoteRebill(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        su = env(su=True)
        # Untaxed, so that two half credits add up to the invoice to the cent.
        cls.product.taxes_id = [Command.clear()]
        # Coverage is billed at the contract's rate, not the grid's.
        cls.contract.wms_risk_coverage_rate = 0.5
        cls.contract.action_wms_validate()
        su["wms.tariff.config"].create(
            {
                "contract_id": cls.contract.id,
                "tariff_model": "insurance",
                "rate_insurance": 0.5,
                "validation_state": "validated",
            }
        )
        common = {
            "contract_id": cls.contract.id,
            "product_id": cls.product.id,
            "quantity": 1.0,
            "recurring_rule_type": "monthly",
            "recurring_interval": 1,
            "date_start": cls.period_start,
        }
        env["contract.line"].create(
            dict(common, name="RISK", qty_type="wms_insurance", price_unit=1.0)
        )
        cls.catalog = su["wms.service.catalog"].create(
            {"name": "Filmage credit", "code": "FILMCR"}
        )
        env["contract.line"].create(
            dict(
                common,
                name="SERV",
                qty_type="wms_service",
                price_unit=SERVICE_PRICE,
                wms_service_catalog_id=cls.catalog.id,
            )
        )
        # The 21 pallets of the fixture carry a declared value: their coverage
        # is billed once, in May.
        pallets = su["wms.pallet"].search([("owner_id", "=", cls.owner.id)])
        pallets.write({"valuation_mode": "declared_value"})
        pallets.write({"declared_value": 1000.0})
        env["wms.service.event"].create(
            {
                "catalog_id": cls.catalog.id,
                "contract_id": cls.contract.id,
                "date": datetime.date(2026, 5, 10),
                "quantity": 2.0,
            }
        )

    # ── helpers ────────────────────────────────────────────────────────

    def _bill(self, period=None):
        start, end = period or (self.period_start, self.period_end)
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract, start, end
        )

    def _approve(self, move):
        move.action_wms_invoice_validate()
        move.action_wms_invoice_confirm()
        self.assertEqual(move.state, "posted")

    def _credit(self, invoice, ratio=1.0):
        refund = invoice._reverse_moves()
        if ratio != 1.0:
            for line in refund.invoice_line_ids:
                line.quantity = line.quantity * ratio
        return refund

    def _month_end(self, today="2026-06-10 08:00:00"):
        with freeze_time(today):
            result = self.env["contract.contract"].action_wms_billing_month_end()
        self.assertEqual(result["error_count"], 0)
        return result

    def _invoices(self):
        return self.env["account.move"].search(
            [("move_type", "=", "out_invoice"), ("partner_id", "=", self.owner.id)]
        )

    def _reverse_and_replace(self, invoice):
        """Odoo's "Reverse and create invoice" (wizard ``modify_moves``)."""
        wizard = (
            invoice.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"reason": "Correction", "journal_id": invoice.journal_id.id})
        )
        wizard.modify_moves()
        return wizard.new_move_ids

    def _net(self, month=MAY):
        """Net posted per billing code for ``month``: invoices minus credits."""
        net = {}
        moves = self.env["account.move"].search(
            [
                ("partner_id", "=", self.owner.id),
                ("state", "=", "posted"),
                ("move_type", "in", ("out_invoice", "out_refund")),
            ]
        )
        for move in moves:
            sign = 1 if move.move_type == "out_invoice" else -1
            origin = move if sign == 1 else move.reversed_entry_id
            for line in move.invoice_line_ids:
                line_month = line.wms_origin_month or origin.x_wms_period_start
                if not line.wms_billing_code or line_month != month:
                    continue
                net[line.wms_billing_code] = round(
                    net.get(line.wms_billing_code, 0.0) + sign * line.price_subtotal, 2
                )
        return net

    def _billed_may(self):
        invoice = self._bill()
        self._approve(invoice)
        expected = self._net()
        # Storage 21 pallets, coverage 21 x 1000 x 0.5 %, services 2 x 15.
        self.assertEqual(expected, {"STO": 210.0, "RISK": 105.0, "SERV": 30.0})
        return invoice, expected

    # ── defect 1: a billed month is corrected by reverse and replace ────

    def test_reverse_and_replace_gives_a_gated_draft_for_the_same_period(self):
        invoice, _expected = self._billed_may()
        pallets = self.env["wms.pallet"].sudo().search([("owner_id", "=", self.owner.id)])
        coverage_lines = pallets.mapped("risk_coverage_invoice_line_id")
        events = self.env["wms.service.event"].search(
            [("contract_id", "=", self.contract.id)]
        )
        service_lines = events.mapped("invoice_line_id")
        self.assertEqual(coverage_lines.move_id | service_lines.move_id, invoice)

        replacement = self._reverse_and_replace(invoice)
        self.assertEqual(len(replacement), 1)
        refund = invoice.reversal_move_ids
        self.assertEqual(refund.state, "posted")
        self.assertEqual(self._net(), {"STO": 0.0, "RISK": 0.0, "SERV": 0.0})
        # The replacement is a 3PL invoice of the same period, held for approval.
        self.assertEqual(replacement.state, "draft")
        self.assertEqual(replacement.x_wms_contract_id, self.contract)
        self.assertEqual(replacement.x_wms_period_start, self.period_start)
        self.assertEqual(replacement.x_wms_period_end, self.period_end)
        self.assertEqual(replacement.x_wms_validation_state, "draft")
        self.assertTrue(replacement.x_wms_needs_approval)
        self.assertEqual(
            set(replacement.invoice_line_ids.mapped("wms_billing_code")),
            {"STO", "RISK", "SERV"},
        )
        with self.assertRaises(UserError):
            replacement.action_post()

        # The correction: one pallet less in storage.
        storage = replacement.invoice_line_ids.filtered(
            lambda line: line.wms_billing_code == "STO"
        )
        storage.quantity = storage.quantity - 1
        self._approve(replacement)
        self.assertEqual(self._net(), {"STO": 200.0, "RISK": 105.0, "SERV": 30.0})

        # The evidence stays with the reversed invoice: nothing is billed twice.
        self.assertEqual(pallets.mapped("risk_coverage_invoice_line_id"), coverage_lines)
        self.assertEqual(events.mapped("invoice_line_id"), service_lines)
        invoices = self._invoices()
        self._month_end()
        self.assertEqual(self._invoices(), invoices)
        june = self._bill(JUNE)
        self.assertFalse(
            june.invoice_line_ids.filtered(lambda line: line.wms_origin_month == MAY)
        )

    def test_reverse_and_replace_after_a_partial_credit(self):
        """The reversal credits what remains: with the partial credit note,
        the credit notes add up to the invoice, never more."""
        invoice, _expected = self._billed_may()
        partial = self._credit(invoice, ratio=0.5)
        self._approve(partial)
        replacement = self._reverse_and_replace(invoice)
        self.assertEqual(len(replacement), 1)
        reversal = invoice.reversal_move_ids - partial
        self.assertEqual(reversal.state, "posted")
        self.assertAlmostEqual(
            partial.amount_total + reversal.amount_total, invoice.amount_total, places=2
        )
        self.assertEqual(self._net(), {"STO": 0.0, "RISK": 0.0, "SERV": 0.0})
        # The invoice is settled by its two credit notes.
        self.assertTrue(invoice.currency_id.is_zero(invoice.amount_residual))
        self.assertEqual(replacement.x_wms_contract_id, self.contract)
        self.assertTrue(replacement.x_wms_needs_approval)
        self._approve(replacement)
        self.assertEqual(self._net(), {"STO": 210.0, "RISK": 105.0, "SERV": 30.0})

    def _plain_credit(self, invoice, price, taxes=None, **values):
        line = {"name": "Goodwill", "quantity": 1.0, "price_unit": price}
        if taxes:
            line["tax_ids"] = [Command.set(taxes.ids)]
        refund = self.env["account.move"].create(
            dict(
                {
                    "move_type": "out_refund",
                    "partner_id": self.owner.id,
                    "reversed_entry_id": invoice.id,
                    "invoice_date": self.period_end,
                    "invoice_line_ids": [Command.create(line)],
                },
                **values,
            )
        )
        refund.action_post()
        return refund

    def _vat(self, amount, account=None, group=None):
        """A sale tax of ``amount`` %, booked on ``account`` if given."""
        values = {"name": "VAT %s" % amount, "amount": amount, "type_tax_use": "sale"}
        if group:
            values["tax_group_id"] = group.id
        tax = self.env["account.tax"].create(values)
        if account:
            (tax.invoice_repartition_line_ids | tax.refund_repartition_line_ids).filtered(
                lambda line: line.repartition_type == "tax"
            ).account_id = account
        return tax

    @staticmethod
    def _tax_by_account(moves):
        """The tax each account carries over ``moves``, in document terms."""
        amounts = {}
        for line in moves.line_ids.filtered("tax_repartition_line_id"):
            amounts[line.account_id] = round(
                amounts.get(line.account_id, 0.0)
                + line.move_id.direction_sign * line.amount_currency,
                2,
            )
        return amounts

    def _assert_credits_settle(self, invoice, credits):
        """The credit notes credit exactly the invoice's base and the tax of
        each of its accounts, with no untaxed rounding line."""
        self.assertAlmostEqual(
            sum(credits.mapped("amount_untaxed")), invoice.amount_untaxed, places=2
        )
        self.assertEqual(self._tax_by_account(credits), self._tax_by_account(invoice))
        for move in credits:
            self.assertFalse(
                move.invoice_line_ids.filtered(lambda line: not line.tax_ids),
                "no untaxed line settles the rounding",
            )
            self.assertTrue(move.company_currency_id.is_zero(sum(move.line_ids.mapped("balance"))))
            self.assertTrue(move.currency_id.is_zero(sum(move.line_ids.mapped("amount_currency"))))
        self.assertTrue(invoice.currency_id.is_zero(invoice.amount_residual))

    def _rounded_globally_partials(self, invoice, taxes, count=4):
        partials = self.env["account.move"]
        for _index in range(count):
            partials |= self._plain_credit(
                invoice, 0.03, taxes=taxes, currency_id=invoice.currency_id.id
            )
        return partials

    def test_reverse_and_replace_after_a_partial_credit_rounded_globally(self):
        """Taxes rounded on the whole document: the reversal recomputed on its
        lines would credit two cents of tax more than what remains."""
        self.env.company.tax_calculation_rounding_method = "round_globally"
        tax = self._vat(20.001)
        self.product.taxes_id = tax
        invoice = self._bill()
        self._approve(invoice)
        # 345 x 20.001 % = 69.00345 -> 69.00; 0.03 x 20.001 % -> 0.01 four
        # times; the 344.88 left would get 68.97945 -> 68.98 of tax, 0.02 more.
        self.assertAlmostEqual(invoice.amount_total, 414.0, places=2)
        partials = self._rounded_globally_partials(invoice, tax)
        self.assertAlmostEqual(sum(partials.mapped("amount_total")), 0.16, places=2)
        replacement = self._reverse_and_replace(invoice)
        self.assertEqual(len(replacement), 1)
        reversal = invoice.reversal_move_ids - partials
        self.assertAlmostEqual(reversal.amount_untaxed, 344.88, places=2)
        self.assertAlmostEqual(reversal.amount_tax, 68.96, places=2)
        self.assertAlmostEqual(reversal.amount_total, 413.84, places=2)
        credits = partials | reversal
        self.assertAlmostEqual(sum(credits.mapped("amount_untaxed")), 345.0, places=2)
        self.assertAlmostEqual(sum(credits.mapped("amount_tax")), 69.0, places=2)
        self._assert_credits_settle(invoice, credits)

    def test_each_tax_account_is_settled_on_its_own(self):
        """Two taxes of one group on two accounts: one would be over-credited
        by two cents, the other under-credited by one; neither offsets the
        other."""
        self.env.company.tax_calculation_rounding_method = "round_globally"
        group = self.env["account.tax.group"].create({"name": "VAT split"})
        account_x, account_y = (
            self.env["account.account"].create(
                {"name": name, "code": code, "account_type": "liability_current"}
            )
            for name, code in (("VAT X", "445711"), ("VAT Y", "445712"))
        )
        tax_x = self._vat(20.001, account_x, group)
        tax_y = self._vat(10.001, account_y, group)
        self.product.taxes_id = tax_x | tax_y
        invoice = self._bill()
        self._approve(invoice)
        # X: 69.00 charged, 0.04 credited, 344.88 -> 68.98 (0.02 too much).
        # Y: 34.50 charged, 0.00 credited, 344.88 -> 34.49 (0.01 too little).
        self.assertEqual(self._tax_by_account(invoice), {account_x: 69.0, account_y: 34.5})
        partials = self._rounded_globally_partials(invoice, tax_x | tax_y)
        self.assertEqual(self._tax_by_account(partials), {account_x: 0.04})
        self._reverse_and_replace(invoice)
        reversal = invoice.reversal_move_ids - partials
        self.assertEqual(
            self._tax_by_account(reversal), {account_x: 68.96, account_y: 34.5}
        )
        self._assert_credits_settle(invoice, partials | reversal)

    def test_a_credit_note_cannot_over_credit_one_tax_account(self):
        """Within the invoice total, a credit note still cannot credit more
        tax on one account than the invoice charged there."""
        group = self.env["account.tax.group"].create({"name": "VAT split"})
        account_x, account_y = (
            self.env["account.account"].create(
                {"name": name, "code": code, "account_type": "liability_current"}
            )
            for name, code in (("VAT X", "445721"), ("VAT Y", "445722"))
        )
        self.product.taxes_id = self._vat(20.0, account_x, group) | self._vat(
            10.0, account_y, group
        )
        invoice = self._bill()
        self._approve(invoice)
        self.assertEqual(self._tax_by_account(invoice), {account_x: 69.0, account_y: 34.5})
        heavy = self._vat(50.0, account_y, group)
        # 100 untaxed and 50 of tax on Y: far below the 448.50 total, but
        # 15.50 more than the 34.50 of tax the invoice charged on Y.
        with self.assertRaisesRegex(UserError, "more than"):
            self._plain_credit(invoice, 100.0, taxes=heavy)
        self.assertFalse(invoice.reversal_move_ids.filtered(lambda m: m.state == "posted"))

    def test_a_tax_booking_refunds_elsewhere_counts_against_the_invoice_tax(self):
        """A tax may book its refunds on another account than its invoices:
        a credit note's tax counts against the tax the invoice charged at the
        same place of that tax's distribution, not against its raw account."""
        invoice_account, refund_account = (
            self.env["account.account"].create(
                {"name": name, "code": code, "account_type": "liability_current"}
            )
            for name, code in (("VAT invoiced", "445731"), ("VAT refunded", "445732"))
        )
        tax = self._vat(20.0, invoice_account)
        tax.refund_repartition_line_ids.filtered(
            lambda line: line.repartition_type == "tax"
        ).account_id = refund_account
        self.product.taxes_id = tax
        invoice = self._bill()
        self._approve(invoice)
        partial = self._credit(invoice, ratio=0.5)
        self._approve(partial)
        self.assertEqual(self._tax_by_account(partial), {refund_account: 34.5})
        self._reverse_and_replace(invoice)
        reversal = invoice.reversal_move_ids - partial
        self.assertEqual(self._tax_by_account(reversal), {refund_account: 34.5})
        self._assert_closed_part_by_part(invoice, partial | reversal)
        # The cap still holds on that tax: nothing is left to credit.
        with self.assertRaisesRegex(UserError, "more than"):
            self._plain_credit(invoice, 10.0, taxes=tax)

    def test_a_credit_note_of_a_tax_never_charged_is_refused_by_name(self):
        """A rate correction goes through Reverse and create, which credits
        the invoice's own taxes: a credit note of another tax is refused, even
        on the same account, and the refusal names that tax."""
        account = self.env["account.account"].create(
            {"name": "VAT shared", "code": "445741", "account_type": "liability_current"}
        )
        self.product.taxes_id = self._vat(20.0, account)
        invoice = self._bill()
        self._approve(invoice)
        other = self._vat(10.0, account)
        other.name = "VAT never charged"
        with self.assertRaisesRegex(UserError, "on VAT never charged.*more than"):
            self._plain_credit(invoice, 10.0, taxes=other)

    def test_a_negative_tax_never_charged_is_refused_too(self):
        """A credit note of a negative tax the invoice never charged lowers
        its total, yet credits a tax the invoice did not apply: refused."""
        invoice, _expected = self._billed_may()
        other = self._vat(-10.0)
        other.name = "Withholding never charged"
        with self.assertRaisesRegex(UserError, "on Withholding never charged.*more than"):
            self._plain_credit(invoice, 100.0, taxes=other)

    def test_a_tax_distributed_at_minus_100_percent_is_credited_partly(self):
        """A tax distributed at plus and minus 100 percent on one account
        charges a negative part: half of it credited leaves the other half,
        not an excess, and the reversal of the invoice closes both."""
        account = self.env["account.account"].create(
            {"name": "VAT self-assessed", "code": "445751", "account_type": "liability_current"}
        )
        tax = self._vat(20.0, account)
        minus = {"repartition_type": "tax", "factor_percent": -100.0, "account_id": account.id}
        # One write: Odoo checks that both distributions match per write.
        tax.write(
            {
                "invoice_repartition_line_ids": [Command.create(dict(minus))],
                "refund_repartition_line_ids": [Command.create(dict(minus))],
            }
        )
        self.product.taxes_id = tax
        invoice = self._bill()
        self._approve(invoice)
        self.assertAlmostEqual(invoice.amount_total, invoice.amount_untaxed, places=2)
        partial = self._credit(invoice, ratio=0.5)
        self._approve(partial)
        self._reverse_and_replace(invoice)
        reversal = invoice.reversal_move_ids - partial
        self._assert_closed_part_by_part(invoice, partial | reversal)

    def test_a_posted_credit_tax_line_never_becomes_cost_of_goods_sold(self):
        """A cost of goods sold line stays out of the tax parts: a posted
        credit note's tax line retyped so would credit tax unseen."""
        self.product.taxes_id = self._vat(20.0)
        invoice = self._bill()
        self._approve(invoice)
        partial = self._credit(invoice, ratio=0.5)
        self._approve(partial)
        tax_line = partial.line_ids.filtered("tax_repartition_line_id")[:1]
        with self.assertRaisesRegex(UserError, "cannot change"):
            tax_line.with_context(skip_invoice_sync=True).write({"display_type": "cogs"})
        self.assertNotEqual(tax_line.display_type, "cogs")

    def test_reverse_and_replace_rounded_globally_in_a_foreign_currency(self):
        """The tax corrected in the invoice's currency keeps its company
        amount at the invoice's rate: the entry stays balanced in both."""
        self.env.company.tax_calculation_rounding_method = "round_globally"
        foreign = self.setup_other_currency("EUR", rates=[("2016-01-01", 2.0)])
        if foreign == self.env.company.currency_id:
            foreign = self.setup_other_currency("CHF", rates=[("2016-01-01", 2.0)])
        self.contract.currency_id = foreign
        tax = self._vat(20.001)
        self.product.taxes_id = tax
        invoice = self._bill()
        self._approve(invoice)
        self.assertEqual(invoice.currency_id, foreign)
        self.assertAlmostEqual(invoice.amount_total, 414.0, places=2)
        partials = self._rounded_globally_partials(invoice, tax)
        self._reverse_and_replace(invoice)
        reversal = invoice.reversal_move_ids - partials
        self.assertEqual(reversal.currency_id, foreign)
        self.assertAlmostEqual(reversal.amount_tax, 68.96, places=2)
        self.assertAlmostEqual(reversal.amount_total, 413.84, places=2)
        company_currency = reversal.company_currency_id
        for line in reversal.line_ids.filtered("tax_repartition_line_id"):
            self.assertAlmostEqual(
                line.balance,
                company_currency.round(line.amount_currency / reversal.invoice_currency_rate),
                places=2,
            )
        self._assert_credits_settle(invoice, partials | reversal)

    def test_reverse_and_replace_after_credits_converted_one_by_one(self):
        """Credits in another currency come back one by one, each at its
        amount rounded to the cent, with no rounding line."""
        invoice, _expected = self._billed_may()
        other = self.env.ref("base.EUR")
        if other == invoice.currency_id:
            other = self.env.ref("base.USD")
        other.active = True
        self.env["res.currency.rate"].create(
            {"currency_id": other.id, "rate": 3.0, "name": "2026-01-01"}
        )
        # Two credits of 0.10 at 3: 0.03 each, 0.06 credited. Converted
        # unrounded, Odoo would round their base together on the reversal,
        # 345 - 0.0667 = 344.93, a cent short of the 344.94 left.
        partials = self.env["account.move"]
        for _index in range(2):
            partials |= self._plain_credit(invoice, 0.1, currency_id=other.id)
        self.assertEqual(partials.mapped("currency_id"), other)
        self._reverse_and_replace(invoice)
        reversal = invoice.reversal_move_ids - partials
        self.assertAlmostEqual(reversal.amount_untaxed, 344.94, places=2)
        self.assertAlmostEqual(reversal.amount_total, 344.94, places=2)
        self.assertEqual(len(reversal.invoice_line_ids), len(invoice.invoice_line_ids) + 2)
        self.assertEqual(reversal.line_ids.currency_id, invoice.currency_id)

    def test_reverse_and_replace_after_a_credit_in_another_currency(self):
        invoice, _expected = self._billed_may()
        other = self.env.ref("base.EUR")
        if other == invoice.currency_id:
            other = self.env.ref("base.USD")
        other.active = True
        self.env["res.currency.rate"].create(
            {"currency_id": other.id, "rate": 0.5, "name": "2026-01-01"}
        )
        # 10 at 0.5 to the invoice's currency: 20 credited.
        partial = self._plain_credit(invoice, 10.0, currency_id=other.id)
        replacement = self._reverse_and_replace(invoice)
        self.assertEqual(len(replacement), 1)
        reversal = invoice.reversal_move_ids - partial
        self.assertAlmostEqual(reversal.amount_total, invoice.amount_total - 20.0, places=2)

    def _other_currency_at_three(self, invoice):
        other = self.env.ref("base.EUR")
        if other == invoice.currency_id:
            other = self.env.ref("base.USD")
        other.active = True
        self.env["res.currency.rate"].create(
            {"currency_id": other.id, "rate": 3.0, "name": "2026-01-01"}
        )
        return other

    def _assert_closed_part_by_part(self, invoice, credits):
        """Every part of the invoice is credited exactly, as the cap counts
        it, and the invoice is settled by its credit notes."""
        currency = invoice.currency_id
        self.assertEqual(set(credits.mapped("state")), {"posted"})
        left = invoice._wms_credit_parts_left(credits, currency)
        self.assertTrue(all(currency.is_zero(amount) for amount in left.values()), left)
        for move in credits:
            self.assertTrue(move.company_currency_id.is_zero(sum(move.line_ids.mapped("balance"))))
            self.assertTrue(move.currency_id.is_zero(sum(move.line_ids.mapped("amount_currency"))))
        self.assertTrue(currency.is_zero(invoice.amount_residual))

    def test_reverse_and_replace_after_a_taxed_credit_in_another_currency(self):
        """A taxed credit in another currency converts to 0.01 of base and
        0.00 of tax, 0.02 at once: the cap counts it by its parts, so the
        reversal of the 413.99 left is posted, not refused at 414.01."""
        self.product.taxes_id = self._vat(20.0)
        invoice = self._bill()
        self._approve(invoice)
        self.assertAlmostEqual(invoice.amount_total, 414.0, places=2)
        other = self._other_currency_at_three(invoice)
        partial = self._plain_credit(
            invoice, 0.04, taxes=self.product.taxes_id, currency_id=other.id
        )
        self.assertAlmostEqual(partial.amount_untaxed, 0.04, places=2)
        self.assertAlmostEqual(partial.amount_tax, 0.01, places=2)
        replacement = self._reverse_and_replace(invoice)
        self.assertEqual(len(replacement), 1)
        reversal = invoice.reversal_move_ids - partial
        self.assertAlmostEqual(reversal.amount_untaxed, 344.99, places=2)
        self.assertAlmostEqual(reversal.amount_tax, 69.0, places=2)
        self._assert_closed_part_by_part(invoice, partial | reversal)

    def test_reverse_and_replace_tax_included_after_a_credit_in_another_currency(self):
        """Tax included: a credit of 0.04 + 0.01 in another currency counts
        0.01 of base and 0.00 of tax, but comes back at its 0.02 total, all
        base. The cent of base is settled on that line, tax included."""
        self.env.company.account_price_include = "tax_included"
        self.product.taxes_id = self._vat(20.0)
        invoice = self._bill()
        self._approve(invoice)
        self.assertEqual(invoice.document_tax_mode, "tax_included")
        self.assertAlmostEqual(invoice.amount_untaxed, 287.5, places=2)
        self.assertAlmostEqual(invoice.amount_tax, 57.5, places=2)
        other = self._other_currency_at_three(invoice)
        partial = self._plain_credit(
            invoice, 0.05, taxes=self.product.taxes_id, currency_id=other.id
        )
        self.assertAlmostEqual(partial.amount_untaxed, 0.04, places=2)
        self.assertAlmostEqual(partial.amount_tax, 0.01, places=2)
        self._reverse_and_replace(invoice)
        reversal = invoice.reversal_move_ids - partial
        self.assertEqual(reversal.document_tax_mode, "tax_included")
        self.assertAlmostEqual(reversal.amount_untaxed, 287.49, places=2)
        self.assertAlmostEqual(reversal.amount_tax, 57.5, places=2)
        self._assert_closed_part_by_part(invoice, partial | reversal)

    def test_converted_base_cent_keeps_the_tax_settled(self):
        """A taxed credit of two lines in another currency: its lines come
        back at 0.01 each, its base counts 0.01 as a whole. The cent of base
        goes on the last converted line, in the invoice's currency, and the
        tax stays settled on its single tax line."""
        self.product.taxes_id = self._vat(20.0)
        invoice = self._bill()
        self._approve(invoice)
        other = self._other_currency_at_three(invoice)
        line = {"name": "Goodwill", "quantity": 1.0, "price_unit": 0.02}
        line["tax_ids"] = [Command.set(self.product.taxes_id.ids)]
        partial = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": self.owner.id,
                "reversed_entry_id": invoice.id,
                "invoice_date": self.period_end,
                "currency_id": other.id,
                "invoice_line_ids": [Command.create(line), Command.create(line)],
            }
        )
        partial.action_post()
        self._reverse_and_replace(invoice)
        reversal = invoice.reversal_move_ids - partial
        # 0.02 at 3 is 0.01 a line, 0.02 back; 0.04 at 3 is 0.01 credited.
        self.assertAlmostEqual(reversal.amount_untaxed, 344.99, places=2)
        self.assertAlmostEqual(reversal.amount_tax, 69.0, places=2)
        converted = reversal.invoice_line_ids.filtered(lambda move_line: move_line.quantity == -1)
        self.assertEqual(len(converted), 2)
        self.assertEqual(converted.currency_id, invoice.currency_id)
        self.assertEqual(sorted(converted.mapped("price_unit")), [0.0, 0.01])
        self.assertEqual(len(reversal.line_ids.filtered("tax_repartition_line_id")), 1)
        self._assert_closed_part_by_part(invoice, partial | reversal)

    def test_reverse_and_replace_of_a_fully_credited_invoice_is_refused(self):
        invoice, _expected = self._billed_may()
        self._approve(self._credit(invoice))
        with self.assertRaises(UserError):
            self._reverse_and_replace(invoice)
        self.assertEqual(len(invoice.reversal_move_ids), 1)

    def test_general_manager_corrects_the_replacement_without_superuser(self):
        """The draft lock of the month-end billing does not reach the
        replacement: the correction is made on it, by an ordinary user."""
        invoice, _expected = self._billed_may()
        dg = new_test_user(
            self.env,
            login="credit_rebill_dg",
            groups="base.group_user,account.group_account_manager,"
            "wms_3pl_billing.group_resp_admin,wms_3pl_billing.group_dg",
            company_id=self.env.company.id,
        )
        replacement = self._reverse_and_replace(invoice.with_user(dg)).with_user(dg)
        self.assertEqual(replacement.x_wms_contract_id, self.contract)
        storage = replacement.invoice_line_ids.filtered(
            lambda line: line.wms_billing_code == "STO"
        )
        storage.quantity = storage.quantity - 1
        self._approve(replacement)
        self.assertEqual(self._net(), {"STO": 200.0, "RISK": 105.0, "SERV": 30.0})

    def test_plain_full_credit_is_an_intended_reduction(self):
        invoice, _expected = self._billed_may()
        self._approve(self._credit(invoice))
        invoices = self._invoices()
        self._month_end()
        self.assertEqual(self._invoices(), invoices)
        self.assertEqual(self._net(), {"STO": 0.0, "RISK": 0.0, "SERV": 0.0})

    def test_a_period_has_one_live_replacement(self):
        invoice, _expected = self._billed_may()
        replacement = self._reverse_and_replace(invoice)
        # The invoice is already fully credited: a second reversal is refused.
        with self.assertRaises(UserError):
            self._reverse_and_replace(invoice)
        # Copied again by hand, the period already has its live replacement.
        values = invoice.with_context(include_business_fields=True).copy_data()[0]
        with self.assertRaises((UserError, ValidationError)):
            self.env["account.move"].create(values)
        self.assertEqual(
            self._invoices().filtered(lambda move: move.state != "cancel"),
            invoice | replacement,
        )

    # ── defect 6: credits never exceed the invoice ──────────────────────

    def test_cumulative_credits_cannot_exceed_the_invoice(self):
        invoice, _expected = self._billed_may()
        self._approve(self._credit(invoice, ratio=0.5))
        full = self._credit(invoice)
        full.action_wms_invoice_validate()
        with self.assertRaisesRegex(UserError, "more than"):
            full.action_wms_invoice_confirm()
        self.assertEqual(full.state, "draft")
        self.assertEqual(self._net()["STO"], 105.0)

    def test_direct_state_write_is_capped_too(self):
        invoice, _expected = self._billed_may()
        self._approve(self._credit(invoice, ratio=0.5))
        full = self._credit(invoice)
        with_evidence_write_capability(full).write({"x_wms_validation_state": "invoiced"})
        with self.assertRaisesRegex(UserError, "more than"):
            full.write({"state": "posted"})

    def test_linking_and_posting_in_one_write_is_capped(self):
        """The cap reads the credited invoice written in the same call."""
        invoice, _expected = self._billed_may()
        self._approve(self._credit(invoice, ratio=0.5))
        refund = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": self.owner.id,
                "invoice_date": self.period_end,
                "invoice_line_ids": [
                    Command.create({"name": "Goodwill", "quantity": 1.0, "price_unit": 200.0})
                ],
            }
        )
        with self.assertRaisesRegex(UserError, "more than"):
            refund.write({"reversed_entry_id": invoice.id, "state": "posted"})
        refund.invalidate_recordset()
        self.assertEqual(refund.state, "draft")
        self.assertFalse(refund.reversed_entry_id)

    def test_a_credit_note_created_posted_is_capped(self):
        """The cap runs at write(): a credit note cannot skip it by being
        created posted, which Odoo 20.0 refuses (account.move create)."""
        invoice, _expected = self._billed_may()
        self._approve(self._credit(invoice, ratio=0.5))
        with self.assertRaisesRegex(UserError, "already in the posted state"):
            self.env["account.move"].create(
                {
                    "move_type": "out_refund",
                    "partner_id": self.owner.id,
                    "reversed_entry_id": invoice.id,
                    "invoice_date": self.period_end,
                    "state": "posted",
                    "invoice_line_ids": [
                        Command.create(
                            {"name": "Goodwill", "quantity": 1.0, "price_unit": 200.0}
                        )
                    ],
                }
            )
        self.assertEqual(len(invoice.reversal_move_ids), 1)

    def test_credit_of_exactly_the_remaining_amount_is_allowed(self):
        invoice, _expected = self._billed_may()
        self._approve(self._credit(invoice, ratio=0.5))
        self._approve(self._credit(invoice, ratio=0.5))
        self.assertEqual(self._net(), {"STO": 0.0, "RISK": 0.0, "SERV": 0.0})

    def test_a_credit_note_keeps_the_invoice_it_credits(self):
        """Repointed, a credit note would free room under its invoice's cap."""
        may, _expected = self._billed_may()
        june = self._bill(JUNE)
        self._approve(june)
        posted = self._credit(may, ratio=0.5)
        self._approve(posted)
        with self.assertRaisesRegex(UserError, "cannot change"):
            posted.reversed_entry_id = june
        with self.assertRaisesRegex(UserError, "cannot change"):
            posted.reversed_entry_id = False
        draft = self._credit(may, ratio=0.5)
        with self.assertRaisesRegex(UserError, "cannot change"):
            draft.reversed_entry_id = june
        # A posted credit note of no invoice cannot be tied to one afterwards.
        unlinked = self._credit(june, ratio=0.5)
        unlinked.sudo().reversed_entry_id = False
        self._approve(unlinked)
        with self.assertRaisesRegex(UserError, "cannot change"):
            unlinked.reversed_entry_id = may
        self.assertEqual(posted.reversed_entry_id, may)

    def test_a_posted_credit_note_keeps_its_amount(self):
        invoice, _expected = self._billed_may()
        refund = self._credit(invoice, ratio=0.5)
        self._approve(refund)
        line = refund.invoice_line_ids[:1]
        with self.assertRaises(UserError):
            refund.write({"invoice_line_ids": [Command.update(line.id, {"quantity": 99.0})]})
        with self.assertRaises(UserError):
            line.write({"quantity": 99.0})
        self.assertAlmostEqual(refund.amount_untaxed, 172.5, places=2)

    def test_a_posted_credit_note_keeps_its_tax_accounts(self):
        """Moved to another tax account, or no longer marked as tax, its tax
        would escape that account's cap."""
        self.product.taxes_id = self._vat(20.0)
        invoice = self._bill()
        self._approve(invoice)
        refund = self._credit(invoice, ratio=0.5)
        self._approve(refund)
        tax_line = refund.line_ids.filtered("tax_repartition_line_id")[:1]
        self.assertTrue(tax_line)
        other = self.env["account.account"].create(
            {"name": "VAT elsewhere", "code": "445729", "account_type": "liability_current"}
        )
        account = tax_line.account_id
        with self.assertRaisesRegex(UserError, "cannot change"):
            tax_line.write({"account_id": other.id})
        with self.assertRaisesRegex(UserError, "cannot change"):
            tax_line.write({"tax_repartition_line_id": False})
        self.assertEqual(tax_line.account_id, account)
        self.assertTrue(tax_line.tax_repartition_line_id)

    def test_a_plain_credit_note_of_a_3pl_invoice_keeps_its_amount(self):
        """Without a 3PL line, a credit note lacks the approval flag; it still
        counts under its invoice's cap, so its amount cannot be raised."""
        invoice, _expected = self._billed_may()
        refund = self.env["account.move"].create(
            {
                "move_type": "out_refund",
                "partner_id": self.owner.id,
                "reversed_entry_id": invoice.id,
                "invoice_date": self.period_end,
                "invoice_line_ids": [
                    Command.create({"name": "Goodwill", "quantity": 1.0, "price_unit": 10.0})
                ],
            }
        )
        self.assertFalse(refund.x_wms_needs_approval)
        refund.action_post()
        self.assertEqual(refund.state, "posted")
        with self.assertRaisesRegex(UserError, "cannot change"):
            refund.invoice_line_ids.write({"quantity": 99.0})
        self.assertAlmostEqual(refund.amount_untaxed, 10.0, places=2)
