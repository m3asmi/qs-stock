# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La revue des zones relais appartient à une société.

La tâche planifiée tourne en superutilisateur et voit toutes les sociétés :
une revue par société, avec ses seules zones et palettes ; un utilisateur ne
lit, ne modifie ni ne supprime que les revues de ses sociétés ; l'alerte de
stagnation part aux siens et nomme sa société.
"""

import importlib.util
from datetime import datetime, timedelta

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests.common import new_test_user
from odoo.tools.misc import file_path

from .test_wms_relay_zone import TestWmsRelayZoneBase


class TestRelayReviewCompany(TestWmsRelayZoneBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Review = cls.env["wms.relay.review"]
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create(
            {"name": "Entrepôt B (relais)", "email": "entrepot-b.relais@example.com"}
        )
        warehouse_b = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_b.id)], limit=1
        )
        cls.zone_b = cls.env["stock.location"].create(
            {
                "name": "Relais B réception",
                "usage": "internal",
                "location_id": warehouse_b.lot_stock_id.id,
                "company_id": cls.company_b.id,
                "wms_is_relay_zone": True,
                "wms_relay_kind": "reception",
            }
        )
        cls.owner_b = cls.env["res.partner"].create({"name": "Client Gamma de B"})
        cls.stock_user_a = new_test_user(
            cls.env,
            login="relais_magasinier_a",
            groups="stock.group_stock_user",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )
        cls.manager_a = new_test_user(
            cls.env,
            login="relais_responsable_a",
            groups="stock.group_stock_manager",
            email="responsable.a.relais@example.com",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )

    def _place_pallet_b(self, days=0):
        env = self.env(
            context=dict(self.env.context, allowed_company_ids=self.company_b.ids)
        )
        package = env["stock.package"].create({"name": "PACK-RELAY-B"})
        env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.zone_b.id,
                "quantity": 10.0,
                "package_id": package.id,
            }
        )
        pallet = env["wms.pallet"].create(
            self._pallet_vals(
                package_id=package.id,
                owner_id=self.owner_b.id,
                company_id=self.company_b.id,
            )
        )
        if days:
            pallet.wms_relay_entered_at = datetime.now() - timedelta(days=days)
        return pallet

    def _reviews_by_company(self, reviews):
        return {review.company_id: review for review in reviews}

    def test_the_cron_makes_one_review_per_company(self):
        self._place_pallet(self.reception, owner=self.owner)
        self._place_pallet_b()

        reviews = self.Review.action_run_daily_review()

        by_company = self._reviews_by_company(reviews)
        # Une revue par société à zones relais, ou à palette en zone relais
        # sans société : A, B, et celles qu'une couche client livre avec leurs
        # propres zones.
        zones = self.env["stock.location"].search([("wms_is_relay_zone", "=", True)])
        in_shared_zones = self.env["wms.pallet"].search(
            [
                ("location_id.wms_is_relay_zone", "=", True),
                ("location_id.company_id", "=", False),
            ]
        )
        reviewed = zones.company_id | in_shared_zones.company_id
        self.assertLessEqual(self.company_a | self.company_b, reviewed)
        self.assertEqual(len(reviews), len(by_company), "une seule par société")
        self.assertEqual(set(by_company), set(reviewed))
        review_a, review_b = by_company[self.company_a], by_company[self.company_b]
        self.assertEqual(review_b.line_ids.location_id, self.zone_b)
        self.assertEqual(review_b.line_ids.owner_id, self.owner_b)
        self.assertEqual(review_b.total_pallet_count, 1)
        self.assertNotIn(self.zone_b, review_a.line_ids.location_id)
        self.assertNotIn(self.owner_b, review_a.line_ids.owner_id)
        self.assertEqual(review_a.total_pallet_count, 1)
        self.assertEqual(review_b.line_ids.company_id, self.company_b)

    def test_a_user_of_a_neither_reads_nor_changes_a_review_of_b(self):
        self._place_pallet_b()
        reviews = self.Review.action_run_daily_review()
        review_b = self._reviews_by_company(reviews)[self.company_b]
        line_b = review_b.line_ids

        for user in (self.stock_user_a, self.manager_a):
            Review = self.Review.with_user(user)
            Line = self.env["wms.relay.review.line"].with_user(user)
            with self.subTest(user=user.login):
                self.assertFalse(Review.search([("id", "=", review_b.id)]))
                self.assertFalse(Line.search([("id", "=", line_b.id)]))
                with self.assertRaises(AccessError):
                    review_b.with_user(user).read(["date"])
        as_manager = review_b.with_user(self.manager_a)
        with self.assertRaises(AccessError):
            as_manager.write({"notes": "Écrit par A"})
        with self.assertRaises(AccessError):
            line_b.with_user(self.manager_a).write({"pallet_count": 99})
        with self.assertRaises(AccessError):
            line_b.with_user(self.manager_a).unlink()
        with self.assertRaises(AccessError):
            as_manager.unlink()
        self.assertTrue(review_b.exists())
        # Le responsable de A garde la main sur les revues de A.
        review_a = self._reviews_by_company(reviews)[self.company_a]
        review_a.with_user(self.manager_a).write({"notes": "Vu"})

    def test_a_review_keeps_its_company_and_a_line_its_review(self):
        """Ni la société d'une revue, ni la revue d'une ligne ne se changent :
        un responsable de A et B donnerait sinon une revue de A à lire à B."""
        manager_ab = new_test_user(
            self.env,
            login="relais_responsable_ab",
            groups="stock.group_stock_manager",
            company_id=self.company_a.id,
            company_ids=[Command.set((self.company_a | self.company_b).ids)],
        )
        self._place_pallet_b()
        by_company = self._reviews_by_company(self.Review.action_run_daily_review())
        review_a, review_b = by_company[self.company_a], by_company[self.company_b]
        allowed = {"allowed_company_ids": (self.company_a | self.company_b).ids}
        with self.assertRaises(UserError):
            review_a.with_user(manager_ab).with_context(**allowed).write(
                {"company_id": self.company_b.id}
            )
        with self.assertRaises(UserError):
            review_a.line_ids[:1].with_user(manager_ab).with_context(**allowed).write(
                {"review_id": review_b.id}
            )
        with self.assertRaises(UserError):
            review_a.line_ids[:1].with_user(manager_ab).with_context(**allowed).write(
                {"company_id": self.company_b.id}
            )
        with self.assertRaises(UserError):
            self.env["wms.relay.review.line"].with_user(manager_ab).with_context(
                **allowed
            ).create(
                {
                    "review_id": review_a.id,
                    "location_id": self.reception.id,
                    "company_id": self.company_b.id,
                }
            )
        self.assertEqual(review_a.company_id, self.company_a)
        self.assertEqual(review_a.line_ids.company_id, self.company_a)

    def test_a_pallet_of_b_in_a_zone_of_a_is_in_no_review_of_a(self):
        """Une palette de B posée dans une zone relais de A : ni son client ni
        son nombre n'entrent dans la revue de A ; elle est journalisée."""
        pallet, _package = self._place_pallet(self.reception, owner=self.owner_b)
        # Écrite en SQL : l'ORM refuse une palette de B dont le colis est rangé
        # chez A ; la revue doit tenir face à une donnée d'avant ce contrôle.
        self.env.cr.execute(
            "UPDATE wms_pallet SET company_id = %s WHERE id = %s",
            (self.company_b.id, pallet.id),
        )
        pallet.invalidate_recordset(["company_id"])

        with self.assertLogs(
            "odoo.addons.wms_relay_zone.models.wms_relay_review", "WARNING"
        ):
            reviews = self.Review.action_run_daily_review()

        review_a = self._reviews_by_company(reviews)[self.company_a]
        self.assertNotIn(self.owner_b, review_a.line_ids.owner_id)
        self.assertEqual(review_a.total_pallet_count, 0)

    def test_the_stagnation_mail_of_b_goes_to_b_and_names_b(self):
        """Le destinataire réglé n'est autorisé que sur A : l'alerte de B part
        au contact de B, et l'objet, l'expéditeur et la signature disent B."""
        self.env["ir.config_parameter"].sudo().set_str(
            self.Review.STAGNATION_RECIPIENTS_PARAM, str(self.manager_a.partner_id.id)
        )
        pallet_b = self._place_pallet_b(days=4)

        reviews = self.Review.action_run_daily_review()

        review_b = self._reviews_by_company(reviews)[self.company_b]
        mail = self.env["mail.mail"].search(
            [("model", "=", "wms.relay.review"), ("res_id", "=", review_b.id)]
        )
        self.assertEqual(len(mail), 1)
        self.assertNotIn(self.manager_a.partner_id, mail.recipient_ids)
        self.assertEqual(mail.recipient_ids, self.company_b.partner_id)
        self.assertIn(f"[{self.company_b.name}]", mail.subject)
        self.assertIn(self.company_b.name, mail.email_from)
        self.assertIn(self.company_b.name, mail.body_html)
        cron_company = self.env.user.company_id.name
        for text in (mail.subject, mail.email_from, mail.body_html):
            self.assertNotIn(cron_company, text)
        # Aucune activité de B n'échoit au responsable de A.
        activities = self.env["mail.activity"].search(
            [("res_model", "=", "wms.pallet"), ("res_id", "=", pallet_b.id)]
        )
        self.assertNotIn(self.manager_a, activities.user_id)

    def test_the_upgrade_splits_a_mixed_review_by_zone_company(self):
        """20.0.2.1.0 : une revue d'avant, mêlant A et B, est partagée par la
        société des zones ; rejouable. Le modèle de courriel est rechargé."""
        review = self.Review.create({"date": "2026-10-01", "notes": "Ancienne"})
        line_a = self.env["wms.relay.review.line"].create(
            {"review_id": review.id, "location_id": self.reception.id, "pallet_count": 2}
        )
        review_b = self.Review.with_company(self.company_b).create(
            {"date": "2026-10-01", "company_id": self.company_b.id}
        )
        line_b = self.env["wms.relay.review.line"].create(
            {"review_id": review_b.id, "location_id": self.zone_b.id, "pallet_count": 1}
        )
        # Les données d'avant : une seule revue, rattachée à la société de la
        # tâche planifiée, pour les lignes des deux sociétés.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE wms_relay_review_line SET review_id = %s, company_id = %s "
            "WHERE id = %s",
            [review.id, self.company_a.id, line_b.id],
        )
        self.env.cr.execute("DELETE FROM wms_relay_review WHERE id = %s", [review_b.id])
        template = self.env.ref("wms_relay_zone.mail_template_relay_stagnation")
        template.subject = "[{{ user.company_id.name }}] Stagnation"
        self.env.invalidate_all()
        before = self.Review.search_count([])

        spec = importlib.util.spec_from_file_location(
            "wms_relay_zone_post_migrate_20_0_2_1_0",
            file_path("wms_relay_zone/migrations/20.0.2.1.0/post-migrate.py"),
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.migrate(self.env.cr, "20.0.2.0.0")
        migration.migrate(self.env.cr, "20.0.2.0.0")  # rejouable
        self.env.invalidate_all()

        self.assertEqual(self.Review.search_count([]), before + 1)
        self.assertEqual(review.company_id, self.company_a)
        self.assertEqual(review.line_ids, line_a)
        split = line_b.review_id
        self.assertNotEqual(split, review)
        self.assertEqual(split.company_id, self.company_b)
        self.assertEqual(line_b.company_id, self.company_b)
        self.assertEqual(split.date, review.date)
        self.assertEqual(split.stagnation_threshold_days, review.stagnation_threshold_days)
        self.assertEqual(split.total_pallet_count, 1)
        self.assertEqual(review.total_pallet_count, 2)
        self.assertIn("object.company_id", template.subject)
        self.assertNotIn("user.company_id", template.subject)

    def test_the_alert_names_the_review_menu_path(self):
        """Le corps, écrit en français, mène au menu de la revue niveau par
        niveau, tel que l'écran français l'affiche."""
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["stock", "wms_security", "wms_relay_zone"], ["fr_FR"]
        )
        menu = self.env.ref("wms_relay_zone.menu_wms_relay_review").with_context(
            lang="fr_FR"
        )
        levels = []
        while menu:
            levels.insert(0, menu.name)
            menu = menu.parent_id
        self.assertEqual(levels[0], "Inventaire")
        template = self.env.ref("wms_relay_zone.mail_template_relay_stagnation")
        self.assertIn(" → ".join(levels), template.body_html)
