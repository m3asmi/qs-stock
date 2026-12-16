# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""La fin de mois se traite société par société.

Une seule exécution couvre toutes les sociétés. Avant ce correctif, elle
envoyait un seul récapitulatif, au nom de la société de l'utilisateur de la
tâche, à tous les responsables logistiques, qui y lisaient les factures des
autres sociétés ; et elle bornait le mois révolu sur le jour UTC du serveur,
quand le relevé de fin de mois suit le jour local de la société.
"""
import datetime

from freezegun import freeze_time

from odoo import Command
from odoo.tests import new_test_user, tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase


@tagged("post_install", "-at_install")
class TestMonthEndPerCompany(TestWmsInvoiceGenerationBase):
    def setUp(self):
        super().setUp()
        self.Contract = self.env["contract.contract"]
        self.Mail = self.env["mail.mail"]
        self.env["ir.config_parameter"].sudo().set_str(
            self.Contract.MONTH_END_RECIPIENTS_PARAM, ""
        )

    def _manager(self, login, company):
        return new_test_user(
            self.env,
            login=login,
            email=f"{login}@example.com",
            groups="base.group_user,wms_security.group_responsable_logistique",
            company_id=company.id,
            company_ids=[Command.set(company.ids)],
        )

    def _month_end_mails(self, company):
        return self.Mail.search(
            [("model", "=", "res.company"), ("res_id", "=", company.id)]
        )

    def test_each_company_gets_its_own_notification(self):
        data = self._setup_two_company_month_end_storage(3.0, 7.0)
        company_a, company_b = self.env.company, data["other_company"]
        manager_a = self._manager("fin_de_mois_a", company_a)
        manager_b = self._manager("fin_de_mois_b", company_b)

        self.Contract.action_wms_billing_month_end()

        mail_a, mail_b = self._month_end_mails(company_a), self._month_end_mails(company_b)
        self.assertEqual((len(mail_a), len(mail_b)), (1, 1))
        self.assertIn(company_a.name, mail_a.subject)
        self.assertIn(company_b.name, mail_b.subject)
        self.assertIn(manager_a.partner_id, mail_a.recipient_ids)
        self.assertNotIn(manager_b.partner_id, mail_a.recipient_ids)
        self.assertIn(manager_b.partner_id, mail_b.recipient_ids)
        self.assertNotIn(manager_a.partner_id, mail_b.recipient_ids)
        move_b = self.env["account.move"].search(
            [("x_wms_contract_id", "=", data["other_contract"].id)]
        )
        self.assertTrue(move_b)
        # La facture de B ne se lit pas dans le récapitulatif de A.
        self.assertNotIn("%.2f" % move_b.amount_total, mail_a.body_html)
        self.assertIn("%.2f" % move_b.amount_total, mail_b.body_html)
        self.assertIn(": 1 facture(s)", mail_a.subject)
        self.assertIn(": 1 facture(s)", mail_b.subject)

    def test_configured_recipient_of_another_company_is_left_out(self):
        data = self._setup_two_company_month_end_storage(3.0, 7.0)
        manager_b = self._manager("fin_de_mois_reglee_b", data["other_company"])
        self.env["ir.config_parameter"].sudo().set_str(
            self.Contract.MONTH_END_RECIPIENTS_PARAM, str(manager_b.partner_id.id)
        )

        self.Contract.action_wms_billing_month_end()

        mail_a = self._month_end_mails(self.env.company)
        self.assertTrue(mail_a)
        self.assertNotIn(manager_b.partner_id, mail_a.recipient_ids)
        self.assertIn(
            manager_b.partner_id,
            self._month_end_mails(data["other_company"]).recipient_ids,
        )

    def test_contact_of_an_archived_user_of_another_company_is_left_out(self):
        """Relecture : le seul compte du contact réglé est archivé et autorisé
        sur B seule ; le récapitulatif de A ne lui part pas."""
        data = self._setup_two_company_month_end_storage(3.0, 7.0)
        manager_b = self._manager("fin_de_mois_archive_b", data["other_company"])
        manager_b.active = False
        self.env["ir.config_parameter"].sudo().set_str(
            self.Contract.MONTH_END_RECIPIENTS_PARAM, str(manager_b.partner_id.id)
        )

        self.Contract.action_wms_billing_month_end()

        mail_a = self._month_end_mails(self.env.company)
        self.assertTrue(mail_a)
        self.assertNotIn(manager_b.partner_id, mail_a.recipient_ids)

    def test_company_contact_of_another_company_user_gets_nothing(self):
        """Relecture : le dernier recours, le contact de la société, est lié à
        un compte autorisé sur B seule ; le récapitulatif de A ne part pas."""
        data = self._setup_two_company_month_end_storage(3.0, 7.0)
        company_a, company_b = self.env.company, data["other_company"]
        self.env["res.users"].create(
            {
                "name": "Compte de B sur le contact de A",
                "login": "fin_de_mois_contact_societe",
                "partner_id": company_a.partner_id.id,
                "company_id": company_b.id,
                "company_ids": [Command.set(company_b.ids)],
            }
        )
        # Ni destinataire réglé ni responsable logistique sur A.
        group = self.env.ref("wms_security.group_responsable_logistique")
        group.user_ids = [Command.clear()]

        with self.assertLogs(
            "odoo.addons.wms_3pl_billing.models.contract_contract", "WARNING"
        ) as logs:
            self.Contract.action_wms_billing_month_end()

        self.assertTrue(
            any("aucun destinataire" in line and company_a.name in line for line in logs.output)
        )
        self.assertFalse(self._month_end_mails(company_a))

    def test_the_elapsed_month_follows_the_company_day(self):
        """00:30 le 1er juillet à Paris, 22:30 UTC le 30 juin : juin est révolu."""
        self._validate_and_confirm()
        company = self.env.company
        company.partner_id.tz = "Europe/Paris"
        if "wms_closing_tz" in company._fields:
            company.wms_closing_tz = "Europe/Paris"

        with freeze_time("2026-06-30 22:30:00"):
            period = self.Contract._wms_billing_period()
            snapshot_month_end = self.env["wms.stock.snapshot"]._wms_monthly_snapshot_date()
            self.Contract.action_wms_billing_month_end()

        self.assertEqual(period[1], snapshot_month_end)
        self.assertEqual(str(period[1]), "2026-06-30")
        move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        self.assertEqual(move.mapped("x_wms_period_end"), [period[1]])

    def test_an_explicit_date_keeps_its_month(self):
        start, end = self.Contract._wms_billing_period(datetime.date(2026, 7, 1))
        self.assertEqual((str(start), str(end)), ("2026-06-01", "2026-06-30"))

    # ── Réglage par société de la fin de mois automatique ──────────────────

    def _contract_moves(self, contract):
        return self.env["account.move"].search([("x_wms_contract_id", "=", contract.id)])

    def _two_companies_b_unticked(self):
        data = self._setup_two_company_month_end_storage(3.0, 7.0)
        self._manager("fin_de_mois_auto_a", self.env.company)
        self._manager("fin_de_mois_auto_b", data["other_company"])
        data["other_company"].wms_month_end_auto = False
        return data

    def test_scheduled_run_skips_an_unticked_company(self):
        """T1 : sans ``companies``, la société décochée n'a ni facture ni
        récapitulatif ; la société cochée est facturée comme avant."""
        data = self._two_companies_b_unticked()

        result = self.Contract.action_wms_billing_month_end()

        self.assertEqual(len(self._contract_moves(data["current_contract"])), 1)
        self.assertFalse(self._contract_moves(data["other_contract"]))
        self.assertEqual(len(self._month_end_mails(self.env.company)), 1)
        self.assertFalse(self._month_end_mails(data["other_company"]))
        self.assertEqual(result["created_count"], 1)

    def test_explicit_companies_bill_an_unticked_company(self):
        """T2 : avec ``companies``, chaque société passée est facturée, cochée
        ou non."""
        data = self._two_companies_b_unticked()

        self.Contract.action_wms_billing_month_end(
            companies=self.env.company | data["other_company"]
        )

        self.assertEqual(len(self._contract_moves(data["current_contract"])), 1)
        self.assertEqual(len(self._contract_moves(data["other_contract"])), 1)

    def test_dg_manual_run_bills_an_unticked_company(self):
        """T3 : le lancement manuel du DG qui travaille sur A et B les facture
        toutes deux, B décochée."""
        data = self._two_companies_b_unticked()
        companies = self.env.company | data["other_company"]
        dg = new_test_user(
            self.env,
            login="fin_de_mois_auto_dg",
            groups="base.group_user,wms_3pl_billing.group_dg,"
            "account.group_account_manager",
            company_id=self.env.company.id,
            company_ids=[Command.set(companies.ids)],
        )

        self.env.ref("wms_3pl_billing.action_wms_billing_month_end_manual").with_user(
            dg
        ).run()

        self.assertEqual(len(self._contract_moves(data["current_contract"])), 1)
        self.assertEqual(len(self._contract_moves(data["other_contract"])), 1)

    def test_a_new_company_is_ticked(self):
        """T4 : une société neuve est cochée par défaut."""
        company = self.env["res.company"].create({"name": "Fin de mois neuve"})
        self.assertTrue(company.wms_month_end_auto)

    def test_the_setting_is_on_the_company_form(self):
        """T5 : le réglage est dans l'arch de la fiche société."""
        view = self.env.ref("base.view_company_form")
        arch = self.env["res.company"].get_view(view.id, "form")["arch"]
        self.assertIn('name="wms_month_end_auto"', arch)
