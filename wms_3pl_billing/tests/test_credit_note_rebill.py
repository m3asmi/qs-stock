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

    def test_reverse_and_replace_after_a_partial_credit_rounded_globally(self):
        """Taxes rounded on the whole document: the reversal recomputed on its
        lines would credit a cent more than what remains."""
        self.env.company.tax_calculation_rounding_method = "round_globally"
        tax = self.env["account.tax"].create(
            {"name": "VAT 20.001", "amount": 20.001, "type_tax_use": "sale"}
        )
        self.product.taxes_id = tax
        invoice = self._bill()
        self._approve(invoice)
        # 345 x 20.001 % = 69.00345 -> 69.00; 0.03 x 20.001 % -> 0.01 four
        # times; the 344.88 left would get 68.97945 -> 68.98 of tax, 0.02 more.
        self.assertAlmostEqual(invoice.amount_total, 414.0, places=2)
        partials = self.env["account.move"]
        for _index in range(4):
            partials |= self._plain_credit(invoice, 0.03, taxes=tax)
        self.assertAlmostEqual(sum(partials.mapped("amount_total")), 0.16, places=2)
        replacement = self._reverse_and_replace(invoice)
        self.assertEqual(len(replacement), 1)
        reversal = invoice.reversal_move_ids - partials
        self.assertAlmostEqual(reversal.amount_total, 413.84, places=2)
        self.assertTrue(invoice.currency_id.is_zero(invoice.amount_residual))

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
