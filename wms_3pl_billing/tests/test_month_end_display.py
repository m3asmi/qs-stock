# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le courriel de fin de mois se lit juste en français (tâche 445).

Lu sur la recette MKZ : un objet « Fin de mois :  facture(s) brouillon » quand
aucun brouillon n'est fait, un contrat en échec « État actuel : draft », des
dates de période en ISO (2026-09-01).
"""

import datetime

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase

SEPTEMBER = (datetime.date(2026, 9, 1), datetime.date(2026, 9, 30))


@tagged("post_install", "-at_install")
class TestMonthEndDisplay(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_3pl_billing"], ["fr_FR"], overwrite=True
        )
        cls.env.company.partner_id.lang = "fr_FR"
        cls.Contract = cls.env["contract.contract"]
        responsable = cls.env["res.partner"].create(
            {"name": "Responsable 445", "email": "resp445@example.com"}
        )
        cls.env["ir.config_parameter"].sudo().set_str(
            cls.Contract.MONTH_END_RECIPIENTS_PARAM, str(responsable.id)
        )

    def _mail_without_invoice(self):
        """Un mois sans brouillon, un contrat en échec : le courriel part."""
        notified = self.Contract._wms_notify_month_end(
            self.env["account.move"], *SEPTEMBER, error_count=1
        )
        self.assertEqual(notified, 1)
        return self.env["mail.mail"].search(
            [("model", "=", "res.company"), ("res_id", "=", self.env.company.id)],
            order="id desc",
            limit=1,
        )

    def test_the_subject_says_zero_invoices(self):
        """Aucun brouillon : l'objet et le corps disent 0 facture(s)."""
        mail = self._mail_without_invoice()
        self.assertIn("Fin de mois : 0 facture(s) brouillon", mail.subject)
        self.assertIn("0</strong> facture(s) brouillon", mail.body_html)

    def test_a_draft_contract_cause_names_the_state_label(self):
        """La cause d'un contrat non validé nomme son état comme on le lit."""
        line = self.contract.contract_line_ids[:1]
        self.assertTrue(line)
        self.assertEqual(self.contract.x_wms_validation_state, "draft")
        with self.assertRaises(UserError) as caught:
            line.with_context(lang="fr_FR")._check_contract_validated()
        message = str(caught.exception)
        self.assertIn("État actuel : Brouillon", message)
        self.assertNotIn("draft", message)

    def test_the_period_dates_are_written_in_french(self):
        """Les dates de la période s'écrivent dans la langue de la société,
        jamais en ISO."""
        body = self._mail_without_invoice().body_html
        self.assertNotIn("2026-09-01", body)
        self.assertNotIn("2026-09-30", body)
        self.assertIn("01/09/2026", body)
        self.assertIn("30/09/2026", body)
