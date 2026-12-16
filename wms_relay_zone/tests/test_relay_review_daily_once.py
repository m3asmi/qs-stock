# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une revue des zones relais par société et par jour, au jour de la société.

Le point d'entrée public ne prend pas de date : un responsable de stock ne
crée pas par appel distant une revue datée d'un autre jour. Un second passage
le même jour rend la revue du jour, sans nouvelle revue ni second courriel.
"""

from datetime import datetime, timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.service.model import call_kw
from odoo.tests.common import new_test_user

from .test_wms_relay_zone import TestWmsRelayZoneBase


class TestRelayReviewDailyOnce(TestWmsRelayZoneBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Review = cls.env["wms.relay.review"]
        cls.company_a = cls.env.company
        cls.manager_a = new_test_user(
            cls.env,
            login="relais_responsable_jour",
            groups="stock.group_stock_manager",
            email="responsable.jour.relais@example.com",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )
        cls.cron = cls.env.ref("wms_relay_zone.ir_cron_wms_relay_daily_review")

    def _as_manager(self):
        return self.Review.with_user(self.manager_a).with_context(
            allowed_company_ids=self.company_a.ids
        )

    def _cron_env(self):
        """L'environnement du planificateur : l'utilisateur de la tâche, sans
        sociétés activées dans le contexte."""
        return self.env(user=self.cron.user_id.id, context={})

    def _run_cron(self):
        env = self._cron_env()
        return env["ir.actions.server"].browse(self.cron.ir_actions_server_id.id).run()

    def _reviews_of_a(self, day):
        return self.Review.search(
            [("company_id", "=", self.company_a.id), ("date", "=", day)]
        )

    def test_rpc_cannot_date_a_review(self):
        """Ni en argument nommé ni en positionnel : la date n'est pas celle de
        l'appelant, et la variante datée n'est pas joignable à distance."""
        model = self._as_manager()
        with self.assertRaises(TypeError):
            call_kw(model, "action_run_daily_review", [], {"date": "2020-01-01"})
        with self.assertRaises(TypeError):
            call_kw(model, "action_run_daily_review", ["2020-01-01"], {})
        with self.assertRaises(AccessError):
            call_kw(model, "_wms_run_daily_review", [], {"date": "2020-01-01"})
        self.assertFalse(self.Review.search([("date", "=", "2020-01-01")]))

    def test_manager_runs_today_once_by_rpc(self):
        """Le lancement manuel reste permis au responsable, au jour de sa
        société ; relancé le même jour, il rend la même revue."""
        self.company_a.partner_id.tz = "Europe/Paris"
        model = self._as_manager()
        first = call_kw(model, "action_run_daily_review", [], {})
        second = call_kw(model, "action_run_daily_review", [], {})
        self.assertTrue(first)
        self.assertEqual(second, first)
        review = self.Review.browse(first)
        self.assertEqual(review.company_id, self.company_a)
        self.assertEqual(
            review.date,
            fields.Date.context_today(self.Review.with_context(tz="Europe/Paris")),
        )

    def test_two_cron_runs_the_same_day_make_one_review_and_one_mail(self):
        chef = new_test_user(
            self.env,
            login="chef_relais_jour",
            groups="stock.group_stock_manager",
            email="chef.jour.relais@example.com",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        self.env["ir.config_parameter"].sudo().set_str(
            self.Review.STAGNATION_RECIPIENTS_PARAM, str(chef.partner_id.id)
        )
        pallet, _package = self._place_pallet(self.reception)
        pallet.wms_relay_entered_at = datetime.now() - timedelta(days=4)

        self._run_cron()
        self._run_cron()

        today = fields.Date.context_today(self._cron_env()["wms.relay.review"])
        reviews = self._reviews_of_a(today)
        self.assertEqual(len(reviews), 1, "une seule revue par société et par jour")
        mails = self.env["mail.mail"].search(
            [("model", "=", "wms.relay.review"), ("res_id", "in", reviews.ids)]
        )
        self.assertEqual(len(mails), 1, "un seul courriel de stagnation par jour")

    def test_the_review_day_is_the_company_local_day(self):
        """Le planificateur n'a pas le fuseau de la société : la revue prend
        le jour de la société, comme les autres tâches planifiées."""
        cron_today = fields.Date.context_today(self._cron_env()["wms.relay.review"])
        for tz in ("Pacific/Kiritimati", "Etc/GMT+12"):
            local_today = fields.Date.context_today(self.Review.with_context(tz=tz))
            if local_today != cron_today:
                break
        self.company_a.partner_id.tz = tz

        self._run_cron()

        self.assertEqual(len(self._reviews_of_a(local_today)), 1)
        self.assertFalse(self._reviews_of_a(cron_today))

    def test_another_day_makes_another_review(self):
        today = self.Review._wms_run_daily_review()
        tomorrow = self.Review._wms_run_daily_review(
            date=fields.Date.add(today.filtered(
                lambda review: review.company_id == self.company_a
            ).date, days=1)
        )
        self.assertTrue(tomorrow)
        self.assertFalse(tomorrow & today)

    def test_review_is_named_by_its_day(self):
        review = self.Review._wms_run_daily_review().filtered(
            lambda rev: rev.company_id == self.company_a
        )
        self.assertEqual(len(review), 1)
        self.assertNotIn("wms.relay.review", review.display_name)
        # Le jour au format de la langue du lecteur, pas en ISO (recette client
        # du 24 octobre 2026).
        self.env["res.lang"]._activate_lang("fr_FR")
        self.assertEqual(
            review.with_context(lang="fr_FR").display_name,
            "Revue des zones relais du %s" % review.date.strftime("%d/%m/%Y"),
        )
