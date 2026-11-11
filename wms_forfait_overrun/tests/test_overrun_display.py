# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Ce que l'on lit du dépassement hors de son calcul : le compteur de la
facture, les agrégats des vues, le courriel des mois reportés."""

import importlib.util
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from lxml import etree

from odoo.tests import new_test_user, tagged
from odoo.tools.misc import file_path

from odoo.addons.wms_forfait_overrun.models.wms_overrun_episode import (
    BILLABLE,
    TOLERATED,
)

from .test_overrun_episode import TestWmsOverrunEpisodeBase


@tagged("post_install", "-at_install")
class TestOverrunInvoiceCounter(TestWmsOverrunEpisodeBase):
    """Un comptable sans profil WMS ouvre une facture de dépassement."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.accountant = new_test_user(
            cls.env,
            login="t235_accountant",
            groups="base.group_user,account.group_account_invoice",
        )
        cls.accountant_with_stock = new_test_user(
            cls.env,
            login="t235_accountant_stock",
            groups="base.group_user,account.group_account_invoice,"
            "stock.group_stock_user",
        )

    def _billed_move(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Compteur", 1000.0
        )
        start = datetime(2026, 5, 1)
        counts = [200] * 60 + [0] * 5
        self._hourly_series(owner, contract, start, 1000.0, counts)
        episodes = self.Episode._sync_episodes(
            owner.id, contract.id, start, start + timedelta(hours=len(counts) - 1)
        )
        line = self._invoice_note_line("Facture dépassement")
        episodes.filtered(lambda e: e.state == BILLABLE)._wms_mark_billed(line)
        return line.move_id

    def _form_has_episode_button(self, user):
        arch = self.env["account.move"].with_user(user).get_views(
            [(False, "form")]
        )["views"]["form"]["arch"]
        return bool(
            etree.fromstring(arch).xpath(
                "//button[@name='action_wms_view_overrun_episodes']"
            )
        )

    def test_accountant_without_wms_profile_reads_the_counter(self):
        move = self._billed_move()
        move.invalidate_recordset()
        self.assertEqual(move.with_user(self.accountant).wms_overrun_episode_count, 1)

    def test_episode_button_is_kept_for_who_can_open_episodes(self):
        self.assertFalse(self._form_has_episode_button(self.accountant))
        self.assertTrue(self._form_has_episode_button(self.accountant_with_stock))


@tagged("post_install", "-at_install")
class TestOverrunAggregates(TestWmsOverrunEpisodeBase):
    """Les vues regroupent comme le client web : par l'agrégat de chaque champ."""

    def _grouped(self, model, domain, groupby, names):
        described = model.fields_get(names, ["aggregator"])
        specs = [f"{name}:{described[name]['aggregator']}" for name in names]
        return dict(zip(names, model._read_group(domain, [groupby], specs)[0][1:]))

    def _list_sums(self, xmlid):
        arch = etree.fromstring(self.env.ref(xmlid).arch)
        return {node.get("name") for node in arch.xpath("//field[@sum]")}

    def test_a_day_of_hourly_readings_reads_as_its_average(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Graphe", 1000.0
        )
        self._hourly_series(
            owner, contract, datetime(2026, 5, 1), 1000.0, [0] * 12 + [200] * 12
        )

        day = self._grouped(
            self.Occupancy,
            [("owner_id", "=", owner.id)],
            "record_datetime:day",
            ["pallet_count", "threshold", "overrun_count"],
        )

        self.assertEqual(day["pallet_count"], 1100)
        self.assertEqual(day["threshold"], 1000)
        self.assertEqual(day["overrun_count"], 100)
        self.assertFalse(
            self._list_sums("wms_forfait_overrun.view_wms_occupancy_record_list")
        )

    def test_episodes_of_a_client_never_add_up(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Épisodes", 1000.0
        )
        for day, sustained, value in ((1, 10, 100.0), (10, 30, 300.0)):
            self.Episode.create(
                {
                    "owner_id": owner.id,
                    "contract_id": contract.id,
                    "start_datetime": datetime(2026, 5, day),
                    "peak_overrun": sustained,
                    "sustained_overrun": sustained,
                    "surplus_declared_value": value,
                    "state": TOLERATED,
                }
            )

        grouped = self._grouped(
            self.Episode,
            [("owner_id", "=", owner.id)],
            "owner_id",
            ["sustained_overrun", "surplus_declared_value"],
        )

        self.assertEqual(grouped["sustained_overrun"], 30)
        self.assertEqual(grouped["surplus_declared_value"], 300.0)
        self.assertEqual(
            self._list_sums("wms_forfait_overrun.view_wms_overrun_episode_list"),
            {"duration_hours"},
        )


@tagged("post_install", "-at_install")
class TestOverrunDeferralNotice(TestWmsOverrunEpisodeBase):
    """Le courriel des mois reportés se lit sans connaître Odoo ni UTC."""

    def test_notice_reads_local_time_and_names_no_method(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        company = self.env.company
        company.partner_id.write({"tz": "Africa/Casablanca", "lang": "fr_FR"})
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Report", 1000.0
        )
        first_missing = datetime(2026, 9, 14, 23, 0)
        self.env["wms.overrun.deferral"].sudo().create(
            {
                "contract_id": contract.id,
                "owner_id": owner.id,
                "company_id": company.id,
                "date_start": date(2026, 9, 1),
                "date_end": date(2026, 9, 30),
                "first_missing": first_missing,
                "missing_count": 3,
            }
        )
        Mail = self.env["mail.mail"]
        before = Mail.search([("model", "=", "wms.overrun.deferral")])

        self.env["contract.contract"]._wms_notify_overrun_deferrals()

        mail = Mail.search([("model", "=", "wms.overrun.deferral")]) - before
        self.assertEqual(len(mail), 1)
        local = first_missing.replace(tzinfo=UTC).astimezone(
            ZoneInfo("Africa/Casablanca")
        )
        self.assertNotEqual(local.date(), first_missing.date(), "précondition : UTC+1")
        self.assertIn(local.strftime("%d/%m/%Y %H:%M"), mail.body_html)
        self.assertNotIn("2026-09-14 23:00", mail.body_html)
        for technical in ("UTC", "wms.occupancy.record", "action_backfill"):
            self.assertNotIn(technical, mail.body_html)

    def _open_deferral(self, company):
        owner = self.env["res.partner"].create({"name": f"Client {company.name}"})
        contract = self.env["contract.contract"].create(
            {
                "name": f"Contrat {company.name}",
                "partner_id": owner.id,
                "company_id": company.id,
            }
        )
        return self.env["wms.overrun.deferral"].sudo().create(
            {
                "contract_id": contract.id,
                "owner_id": owner.id,
                "company_id": company.id,
                "date_start": date(2026, 9, 1),
                "date_end": date(2026, 9, 30),
                "missing_count": 3,
            }
        )

    def _two_companies_b_unticked(self):
        company_b = self.env["res.company"].create({"name": "Report Société B"})
        company_b.wms_month_end_auto = False
        deferral_a = self._open_deferral(self.env.company)
        deferral_b = self._open_deferral(company_b)
        return company_b, deferral_a, deferral_b

    def _notices(self, deferral):
        return self.env["mail.mail"].search(
            [("model", "=", "wms.overrun.deferral"), ("res_id", "=", deferral.id)]
        )

    def test_scheduled_run_skips_an_unticked_company(self):
        """La fin de mois planifiée ne prévient pas une société où « Automatic
        Month-end Billing » est décoché : elle n'est pas facturée non plus."""
        _company_b, deferral_a, deferral_b = self._two_companies_b_unticked()
        self.assertTrue(self.env.company.wms_month_end_auto, "précondition")

        result = self.env["contract.contract"].sudo().action_wms_billing_month_end()

        self.assertEqual(len(self._notices(deferral_a)), 1)
        self.assertFalse(self._notices(deferral_b))
        self.assertEqual(result["overrun_deferrals_notified"], 1)

    def test_explicit_companies_notify_an_unticked_company(self):
        """Une fin de mois lancée pour des sociétés précises les prévient
        toutes, cochées ou non."""
        company_b, deferral_a, deferral_b = self._two_companies_b_unticked()

        result = self.env["contract.contract"].sudo().action_wms_billing_month_end(
            companies=self.env.company | company_b
        )

        self.assertEqual(len(self._notices(deferral_a)), 1)
        self.assertEqual(len(self._notices(deferral_b)), 1)
        self.assertEqual(result["overrun_deferrals_notified"], 2)

    def _stored_bodies(self, template):
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT body_html FROM mail_template WHERE id = %s", [template.id]
        )
        return self.env.cr.fetchone()[0]

    def test_migration_removes_only_the_obsolete_text(self):
        """Une langue retouchée sans l'ancien texte reste identique ; une
        langue qui l'a perd seulement le nom technique et « (UTC) »."""
        self.env["res.lang"]._activate_lang("fr_FR")
        template = self.env.ref("wms_forfait_overrun.mail_template_overrun_deferral")
        template.with_context(lang="en_US").body_html = (
            "<p>Première heure manquante (UTC)</p><p>Complétez par le "
            "rattrapage (wms.occupancy.record.action_backfill_occupancy) : "
            "ligne retouchée.</p>"
        )
        template.with_context(lang="fr_FR").body_html = (
            "<p>Corps retouché en français, sans texte obsolète.</p>"
        )
        before = self._stored_bodies(template)
        self.assertIn("action_backfill_occupancy", before["en_US"], "précondition")

        spec = importlib.util.spec_from_file_location(
            "wms_forfait_overrun_post_migrate_20_0_3_2_0",
            file_path("wms_forfait_overrun/migrations/20.0.3.2.0/post-migrate.py"),
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.migrate(self.env.cr, "20.0.3.1.0")
        migration.migrate(self.env.cr, "20.0.3.1.0")  # rejouable
        self.env.invalidate_all()

        after = self._stored_bodies(template)
        self.assertEqual(set(after), set(before), "aucune langue retirée")
        self.assertEqual(after["fr_FR"], before["fr_FR"])
        self.assertEqual(
            after["en_US"],
            before["en_US"]
            .replace("(wms.occupancy.record.action_backfill_occupancy)", "")
            .replace(" (UTC)", ""),
        )


@tagged("post_install", "-at_install")
class TestOverrunEpisodeName(TestWmsOverrunEpisodeBase):
    """Le fil d'ariane affichait « wms.overrun.episode,1 »."""

    def test_an_episode_is_named_by_its_client_and_its_start_date(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Nommé", 1000.0
        )
        # 23 h 30 UTC : le 2 mai pour un lecteur à Tokyo, le 1er à Londres.
        episode = self.Episode.create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "start_datetime": datetime(2026, 5, 1, 23, 30),
                "state": TOLERATED,
            }
        )
        utc = episode.with_context(lang="en_US", tz="UTC")
        tokyo = episode.with_context(lang="en_US", tz="Asia/Tokyo")
        self.assertEqual(utc.display_name, "Client Nommé — 05/01/2026")
        self.assertEqual(tokyo.display_name, "Client Nommé — 05/02/2026")
