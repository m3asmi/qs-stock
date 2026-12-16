# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le courriel de fin de mois se lit juste en français (tâche 445).

Lu sur la recette client : un objet « Fin de mois :  facture(s) brouillon » quand
aucun brouillon n'est fait, un contrat en échec « État actuel : draft », des
dates de période en ISO (2026-09-01).
"""

import datetime

from freezegun import freeze_time

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase

SEPTEMBER = (datetime.date(2026, 9, 1), datetime.date(2026, 9, 30))


class _Rollback(Exception):
    """Défait la fin de mois de référence, faite sous un point de reprise."""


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

    def test_uncovered_warning_uses_template_language_and_keeps_custom_body(self):
        template = self.env.ref("wms_3pl_billing.mail_template_month_end_review")
        template.write({
            "lang": "fr_FR",
            "body_html": "<p>Custom month-end recap</p>",
        })
        self.env.company.partner_id.lang = "en_US"
        self.env.user.lang = "en_US"

        notified = self.Contract.with_context(lang="en_US")._wms_notify_month_end(
            self.env["account.move"],
            *SEPTEMBER,
            uncovered_stock=[{
                "owner": "Owner <unsafe>",
                "company": self.env.company.name,
                "month": SEPTEMBER[0],
                "first_day": SEPTEMBER[0],
            }],
        )

        self.assertEqual(notified, 1)
        mail = self.env["mail.mail"].search([
            ("model", "=", "res.company"),
            ("res_id", "=", self.env.company.id),
        ], order="id desc", limit=1)
        self.assertIn("Custom month-end recap", mail.body_html)
        self.assertIn("Stock sans contrat couvrant la période", mail.body_html)
        self.assertIn("Owner &lt;unsafe&gt;", mail.body_html)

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

    def _draft_contract(self):
        """Un second contrat, resté en brouillon, avec du stock et un tarif."""
        owner = self.env["res.partner"].create({"name": "QA 445 Draft Owner"})
        self._wms_pallets(3, owner=owner)
        contract = self.Contract.create(
            {
                "name": "QA 445 draft contract",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 10.0,
                "rate_storage_late": 5.0,
                "late_rule": "none",
            }
        ).action_validate()
        self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "Storage",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 10.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        return contract

    def _month_end_as_english_user(self, company_lang):
        """La fin de mois de juin lancée par un utilisateur anglophone :
        les libellés des lignes facturées et le dernier courriel. 22:30 UTC
        le 30 juin, 00:30 le 1er juillet à Paris : juin est révolu."""
        company = self.env.company
        company.partner_id.lang = company_lang
        company.partner_id.tz = "Europe/Paris"
        if "wms_closing_tz" in company._fields:
            company.wms_closing_tz = "Europe/Paris"
        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with freeze_time("2026-06-30 22:30:00"), self.assertLogs(logger, "ERROR"):
            self.Contract.with_context(lang="en_US").action_wms_billing_month_end()
        move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        self.assertEqual(len(move), 1)
        mail = self.env["mail.mail"].search(
            [("model", "=", "res.company"), ("res_id", "=", self.env.company.id)],
            order="id desc",
            limit=1,
        )
        return move.invoice_line_ids.mapped("name"), mail.body_html

    def test_an_english_user_sends_the_french_cause_with_its_label(self):
        """Lancée par un utilisateur anglophone pour une société française,
        la fin de mois écrit la cause d'un contrat non validé en français,
        avec « Brouillon » ; les lignes de facture restent celles d'une
        société anglophone : seul le courriel change de langue."""
        self.env.user.lang = "en_US"
        self._validate_and_confirm()
        self._draft_contract()
        with self.assertRaises(_Rollback), self.env.cr.savepoint():
            reference, _body = self._month_end_as_english_user("en_US")
            raise _Rollback
        self.env.invalidate_all()
        lines, body = self._month_end_as_english_user("fr_FR")
        self.assertIn("doit être validé par la DG", body)
        self.assertIn("État actuel : Brouillon", body)
        self.assertNotIn("Current state", body)
        self.assertEqual(lines, reference)

    def test_the_period_dates_are_written_in_french(self):
        """Les dates de la période s'écrivent dans la langue de la société,
        jamais en ISO."""
        body = self._mail_without_invoice().body_html
        self.assertNotIn("2026-09-01", body)
        self.assertNotIn("2026-09-30", body)
        self.assertIn("01/09/2026", body)
        self.assertIn("30/09/2026", body)
