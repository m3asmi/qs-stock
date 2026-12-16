# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestCommitmentCompanySequence(TransactionCase):
    """Each company numbers its stock commitments with its own sequence."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Commitment numbering B"})
        cls.partner = cls.env["res.partner"].create({"name": "Commitment customer"})

    def _commitment(self, company):
        return self.env["qs.stock.commitment"].create(
            {"partner_id": self.partner.id, "company_id": company.id}
        )

    def test_each_company_has_its_own_numbers(self):
        first_a = self._commitment(self.company_a)
        self._commitment(self.company_a)
        first_b = self._commitment(self.company_b)
        self.assertEqual(first_b.name, first_a.name)
        self.assertNotEqual(self._commitment(self.company_b).name, first_b.name)
