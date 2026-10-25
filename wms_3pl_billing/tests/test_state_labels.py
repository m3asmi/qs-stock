# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""A refused 3PL invoice approval or posting names the billing state as the
user reads it, in their language, never by its technical code."""

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase


@tagged("post_install", "-at_install")
class TestStateLabels(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_3pl_billing"], ["fr_FR"], overwrite=True
        )
        cls.contract.action_wms_validate()

    def _draft_invoice(self):
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertEqual(move.x_wms_validation_state, "draft")
        return move.with_context(lang="fr_FR")

    def _refusal(self, action):
        with self.assertRaises(UserError) as caught:
            action()
        return str(caught.exception)

    def test_posting_refusal_names_the_state_label(self):
        move = self._draft_invoice()
        message = self._refusal(move.action_post)
        self.assertIn("État de facturation actuel : Brouillon", message)
        self.assertNotIn("draft", message)

    def test_dg_refusal_names_the_state_label(self):
        move = self._draft_invoice()
        message = self._refusal(move.action_wms_invoice_confirm)
        self.assertIn("État actuel : Brouillon", message)
        self.assertNotIn("draft", message)

    def test_resp_admin_refusal_names_the_state_label(self):
        move = self._draft_invoice()
        move.action_wms_invoice_validate()
        message = self._refusal(move.action_wms_invoice_validate)
        self.assertIn("« Validé (Resp. Admin) »", message)
        self.assertNotIn("validated", message)

    def test_tariff_config_name_reads_the_model_label(self):
        """A tariff configuration is named by its tariff model as the user reads it."""
        config = self.env["wms.tariff.config"].search(
            [("contract_id", "=", self.contract.id), ("tariff_model", "=", "storage")], limit=1
        )
        self.assertEqual(
            config.with_context(lang="fr_FR").display_name,
            f"{self.contract.name} / Entreposage (palette/mois)",
        )

    def test_tariff_config_name_follows_each_reader_language(self):
        """A name read in one language is not served to a reader of another."""
        config = self.env["wms.tariff.config"].search(
            [("contract_id", "=", self.contract.id), ("tariff_model", "=", "storage")], limit=1
        )
        english = config.with_context(lang="en_US").display_name
        self.assertEqual(
            config.with_context(lang="fr_FR").display_name,
            f"{self.contract.name} / Entreposage (palette/mois)",
        )
        self.assertNotEqual(english, config.with_context(lang="fr_FR").display_name)
