# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Rewriting its current company keeps the journal of a 3PL contract.

OCA ``contract`` recomputes ``journal_id`` (stored, computed from the company)
at every write of ``company_id``, even with the current value: a sales journal
chosen by hand would silently go back to the company's default one. Only a
real change of company recomputes it.
"""

from odoo import Command
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common_invoice_generation import TestWmsInvoiceGenerationBase


@tagged("post_install", "-at_install")
class TestContractCompanyKeepsJournal(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.company_data["company"]
        cls.other_data = cls.setup_other_company(name="Second journal billing company")
        cls.other_company = cls.other_data["company"]
        cls.both = cls.company | cls.other_company

    def _second_sales_journal(self, company, code):
        """A sales journal of ``company`` that OCA never picks by default."""
        journal = self.env["account.journal"].create(
            {
                "name": "Hand-picked sales journal %s" % code,
                "code": code,
                "type": "sale",
                "company_id": company.id,
                "sequence": 99,
            }
        )
        self.assertNotEqual(journal, self._default_sales_journal(company))
        return journal

    def _default_sales_journal(self, company):
        return (
            self.other_data if company == self.other_company else self.company_data
        )["default_journal_sale"]

    def _contract(self, company_data, name, journal=None):
        """An approved, tariffed 3PL contract of its own client, on ``journal``."""
        owner = self.env["res.partner"].create({"name": "%s owner" % name})
        contract, _line = self._create_storage_contract(
            company_data, owner, self.product, name, self.period_start
        )
        self.assertEqual(contract.x_wms_validation_state, "validated")
        if journal:
            contract.journal_id = journal
            self.assertEqual(contract.journal_id, journal)
        return contract

    def test_same_company_alone_keeps_the_hand_picked_journal(self):
        journal = self._second_sales_journal(self.company, "SALK1")
        contract = self._contract(self.company_data, "Same company alone", journal)

        contract.write({"company_id": self.company.id})

        self.assertEqual(contract.company_id, self.company)
        self.assertEqual(contract.journal_id, journal)

    def test_same_company_with_another_field_keeps_the_hand_picked_journal(self):
        journal = self._second_sales_journal(self.company, "SALK2")
        contract = self._contract(self.company_data, "Same company renamed", journal)

        contract.write({"company_id": self.company.id, "name": "Renamed contract"})

        self.assertEqual(contract.name, "Renamed contract")
        self.assertEqual(contract.company_id, self.company)
        self.assertEqual(contract.journal_id, journal)

    def test_same_company_with_an_explicit_journal_keeps_that_journal(self):
        contract = self._contract(self.company_data, "Same company new journal")
        journal = self._second_sales_journal(self.company, "SALK3")

        contract.write({"company_id": self.company.id, "journal_id": journal.id})

        self.assertEqual(contract.journal_id, journal)

    def test_a_validator_moving_the_contract_recomputes_its_journal(self):
        journal = self._second_sales_journal(self.company, "SALK4")
        contract = self._contract(self.company_data, "Moved by a validator", journal)
        validator = new_test_user(
            self.env,
            login="company_journal_validator",
            groups="base.group_user,account.group_account_manager,"
            "wms_security.group_tariff_validate",
            company_id=self.company.id,
            company_ids=[Command.set(self.both.ids)],
        )

        contract.with_user(validator).with_context(
            allowed_company_ids=self.both.ids
        ).write({"company_id": self.other_company.id})

        self.assertEqual(contract.company_id, self.other_company)
        self.assertEqual(contract.journal_id.type, "sale")
        self.assertEqual(contract.journal_id.company_id, self.other_company)

    def test_the_superuser_moving_the_contract_recomputes_its_journal(self):
        journal = self._second_sales_journal(self.company, "SALK5")
        contract = self._contract(self.company_data, "Moved by the superuser", journal)

        contract.sudo().write({"company_id": self.other_company.id})

        self.assertEqual(contract.company_id, self.other_company)
        self.assertEqual(contract.journal_id.type, "sale")
        self.assertEqual(contract.journal_id.company_id, self.other_company)

    def test_one_real_change_in_a_multi_record_write_recomputes_every_journal(self):
        """One contract already in the target company, one moving there: no
        error, and OCA recomputes the journal of both, as for a real write."""
        moving = self._contract(
            self.company_data, "Moving with another", self._second_sales_journal(
                self.company, "SALK6"
            )
        )
        staying = self._contract(
            self.other_data, "Already there", self._second_sales_journal(
                self.other_company, "SALK7"
            )
        )

        (moving | staying).sudo().write({"company_id": self.other_company.id})

        default = self._default_sales_journal(self.other_company)
        self.assertEqual((moving | staying).mapped("company_id"), self.other_company)
        self.assertEqual(moving.journal_id.company_id, self.other_company)
        self.assertEqual(moving.journal_id.type, "sale")
        self.assertEqual(staying.journal_id, default)
