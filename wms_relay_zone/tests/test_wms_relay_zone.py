# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

"""Tests du module ``wms_relay_zone``.

Couverture : les cinq types de zone relais, sur des zones créées par les
tests (les cinq zones livrées sont la donnée de l'exploitant, vérifiée par la recette du déploiement), l'invariant INV-095 (une zone relais
n'est jamais un emplacement `bin` du moteur de proposition), l'invariant
INV-096 (l'âge de résidence d'une palette en zone relais n'est jamais inconnu),
la sortie de zone relais par un transfert ordinaire, et la revue quotidienne
obligatoire.
"""

from datetime import datetime, timedelta

from freezegun import freeze_time

from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, new_test_user


class TestWmsRelayZoneBase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.other_owner = cls.env["res.partner"].create({"name": "Client Beta"})
        # wms_onssa_ma (TASK-053) rend le code obligatoire sur la catégorie.
        category_vals = {"name": "PEC congelés"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "RELAY_PEC"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Sardine congelée",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")

        # Une zone relais de chacun des cinq types, créée ici comme le
        # fichier de données de l'exploitant crée les siennes : emplacement interne
        # rattaché directement au stock, sans zone de stockage parent. Les
        # tests ne lisent pas les zones livrées, qui sont la donnée de l'exploitant
        # (vérifiée par la recette du déploiement).
        cls.reception = cls._create_relay_zone("Relais test réception", "reception")
        cls.transfert = cls._create_relay_zone("Relais test transfert", "transfert")
        cls.quarantaine = cls._create_relay_zone(
            "Relais test quarantaine", "quarantaine"
        )
        cls.dlc = cls._create_relay_zone("Relais test DLC lot", "dlc-complet")
        cls.entame = cls._create_relay_zone("Relais test entamées", "entame")

    @classmethod
    def _create_relay_zone(cls, name, kind):
        return cls.env["stock.location"].create(
            {
                "name": name,
                "usage": "internal",
                "location_id": cls.stock.id,
                "wms_is_relay_zone": True,
                "wms_relay_kind": kind,
            }
        )

    def _pallet_vals(self, **overrides):
        vals = {
            "owner_id": self.owner.id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": 10,
            "dimension_id": self.dimension.id,
            "reception_datetime": datetime(2026, 8, 20, 8, 0, 0),
        }
        vals.update(overrides)
        return vals

    def _place_pallet(self, location, owner=None):
        """Crée une palette dont le colis est positionné dans ``location``."""
        package = self.env["stock.package"].create({"name": "PACK-RELAY"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "quantity": 10.0,
                "package_id": package.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            self._pallet_vals(
                package_id=package.id, owner_id=(owner or self.owner).id
            )
        )
        return pallet, package

    def _own_review(self, reviews):
        """La revue de la société des tests parmi celles du cron, qui en fait
        une par société à zones relais : une couche client peut en livrer une
        autre, avec ses propres zones."""
        review = reviews.filtered(lambda rev: rev.company_id == self.env.company)
        self.assertEqual(len(review), 1, "une revue de la société des tests")
        return review


class TestRelayZonesData(TestWmsRelayZoneBase):
    # Les cinq zones livrées et leur forme (pas des `bin`) sont la donnée de
    # l'exploitant : leurs tests sont dans la recette du déploiement.

    def test_relay_kind_requires_relay_flag(self):
        with self.assertRaises(ValidationError):
            self.env["stock.location"].create(
                {
                    "name": "Zone sans flag",
                    "usage": "internal",
                    "location_id": self.stock.id,
                    "wms_relay_kind": "reception",
                }
            )

    def test_relay_zone_cannot_be_inside_storage_zone(self):
        """INV-095 : une zone relais n'appartient à aucune zone de stockage."""
        zone = self.env["stock.location"].create(
            {"name": "Zone stockage", "is_zone": True}
        )
        area = self.env["stock.location"].create(
            {"name": "Area", "location_id": zone.id}
        )
        bin_loc = self.env["stock.location"].create(
            {"name": "Bin", "location_id": area.id}
        )
        self.assertEqual(bin_loc.location_kind, "bin")
        with self.assertRaises(ValidationError):
            bin_loc.write({"wms_is_relay_zone": True})


class TestPalletRelayAge(TestWmsRelayZoneBase):
    def test_pallet_entering_relay_zone_tracks_age(self):
        """INV-096 : entrée en zone relais → âge connu dès le départ."""
        pallet, _pkg = self._place_pallet(self.reception)
        self.assertTrue(pallet.wms_relay_entered_at, "Horodatage d'entrée attendu")
        self.assertEqual(pallet.wms_relay_since, 0, "Âge initial = 0")

    def test_age_never_unknown_in_relay_zone(self):
        pallet, _pkg = self._place_pallet(self.reception)
        # 3 jours plus tôt → âge = 3, jamais inconnu/None (INV-096).
        pallet.wms_relay_entered_at = datetime.now() - timedelta(days=3)
        self.assertEqual(pallet.wms_relay_since, 3)
        self.assertIsNotNone(pallet.wms_relay_since)

    def test_age_counts_the_days_of_the_reader_time_zone(self):
        """Entrée à 00:30 à Lagos (23:30 UTC la veille), lue le jour même : âge 0.

        Le jour courant se lit dans le fuseau du lecteur ; le jour d'entrée se
        lisait en UTC, et la palette vieillissait d'un jour dès son entrée.
        """
        pallet, _pkg = self._place_pallet(self.reception)
        pallet.wms_relay_entered_at = datetime(2026, 10, 20, 23, 30)
        with freeze_time("2026-10-21 10:00:00"):
            pallet = pallet.with_context(tz="Africa/Lagos")
            pallet._compute_wms_relay_since()
            self.assertEqual(pallet.wms_relay_since, 0)

    def test_leaving_relay_zone_resets_age(self):
        pallet, pkg = self._place_pallet(self.reception)
        self.assertTrue(pallet.wms_relay_entered_at)
        # Sortie vers un emplacement de stockage normal : quitte la zone relais.
        landing = self.env["stock.location"].create(
            {"name": "Chambre C", "usage": "internal", "location_id": self.stock.id}
        )
        pkg.write({"location_id": landing.id})
        self.assertFalse(pallet.location_id.wms_is_relay_zone)
        self.assertFalse(pallet.wms_relay_entered_at, "Âge réinitialisé")
        self.assertEqual(pallet.wms_relay_since, 0)

    def test_pallet_outside_relay_zone_has_zero_age(self):
        pallet = self.env["wms.pallet"].create(self._pallet_vals())
        self.assertFalse(pallet.location_id)
        self.assertEqual(pallet.wms_relay_since, 0)


class TestPalletExitRelayZone(TestWmsRelayZoneBase):
    def test_pallet_has_no_direct_exit_method(self):
        """La sortie de zone relais n'existe plus en raccourci : elle passe
        par un transfert, qui laisse sa trace de mouvement."""
        self.assertFalse(hasattr(self.env["wms.pallet"], "wms_action_exit_relay_zone"))

    def test_exit_by_internal_transfer_moves_and_resets(self):
        pallet, package = self._place_pallet(self.reception)
        self.assertTrue(pallet.wms_relay_entered_at)
        landing = self.env["stock.location"].create(
            {"name": "Chambre D", "usage": "internal", "location_id": self.stock.id}
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_internal").id,
                "location_id": self.reception.id,
                "location_dest_id": landing.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 10.0,
                "location_id": self.reception.id,
                "location_dest_id": landing.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, package)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        pallet.invalidate_recordset()
        self.assertEqual(package.location_id, landing)
        self.assertEqual(pallet.location_id, landing)
        self.assertFalse(pallet.wms_relay_entered_at, "Âge réinitialisé après sortie")
        self.assertEqual(pallet.wms_relay_since, 0)


class TestDailyReview(TestWmsRelayZoneBase):
    def test_review_groups_by_zone_and_owner(self):
        pallet_a, _p = self._place_pallet(self.reception, owner=self.owner)
        pallet_b, _p = self._place_pallet(self.reception, owner=self.other_owner)
        pallet_c, _p = self._place_pallet(self.dlc, owner=self.owner)

        review = self._own_review(self.env["wms.relay.review"].action_run_daily_review())

        self.assertTrue(review)
        self.assertEqual(review.date, datetime.now().date())
        lines = review.line_ids
        # 3 groupes (palettes) + zones vides (transfert, quarantaine, entame,
        # réception déjà couverte, dlc déjà couverte) → 3 lignes réelles.
        populated = {
            (ln.location_id.id, ln.owner_id.id): ln.pallet_count
            for ln in lines
            if ln.pallet_count
        }
        self.assertEqual(
            populated,
            {
                (self.reception.id, self.owner.id): 1,
                (self.reception.id, self.other_owner.id): 1,
                (self.dlc.id, self.owner.id): 1,
            },
        )
        self.assertEqual(review.total_pallet_count, 3)

    def test_review_records_oldest_age(self):
        pallet, _p = self._place_pallet(self.reception)
        pallet.wms_relay_entered_at = datetime.now() - timedelta(days=4)

        review = self._own_review(self.env["wms.relay.review"].action_run_daily_review())
        line = review.line_ids.filtered(
            lambda ln: ln.location_id == self.reception
            and ln.owner_id == self.owner
        )
        self.assertTrue(line)
        self.assertEqual(line.pallet_count, 1)
        self.assertEqual(line.oldest_relay_since, 4)

    def test_empty_relay_zones_get_zero_line(self):
        review = self._own_review(self.env["wms.relay.review"].action_run_daily_review())
        zones = set(review.line_ids.mapped("location_id"))
        # Toutes les zones relais de la société, et celles sans société, les
        # cinq vides de la fixture comprises ; que ce soient exactement les cinq
        # zones de l'exploitant est vérifié avec la donnée, dans la recette du
        # déploiement.
        relay_zones = set(
            self.env["stock.location"].search(
                [
                    ("wms_is_relay_zone", "=", True),
                    ("company_id", "in", [self.env.company.id, False]),
                ]
            )
        )
        self.assertLessEqual(
            {self.reception, self.transfert, self.quarantaine, self.dlc, self.entame},
            relay_zones,
        )
        self.assertEqual(
            zones,
            relay_zones,
            "Chaque zone relais est passée en revue, même vide",
        )
        for ln in review.line_ids:
            if not ln.owner_id:
                self.assertEqual(ln.pallet_count, 0)
                self.assertEqual(ln.oldest_relay_since, 0)

    def test_daily_cron_is_defined(self):
        cron = self.env.ref("wms_relay_zone.ir_cron_wms_relay_daily_review")
        self.assertTrue(cron)
        self.assertEqual(cron.interval_type, "days")
        self.assertEqual(cron.interval_number, 1)
        self.assertEqual(cron.state, "code")
        self.assertIn("action_run_daily_review", cron.code)


class TestRelayStagnationAlert(TestWmsRelayZoneBase):
    """Seuil de stagnation configurable et alerte poussée.

    La règle demande « date_move > X jours configurables » et nomme
    un destinataire : le chef d'entrepôt. Avant cette série, le seuil valait 2
    en dur et la stagnation ne sortait qu'en journal — personne n'était prévenu.
    """

    def setUp(self):
        super().setUp()
        self.Review = self.env["wms.relay.review"]
        self.Params = self.env["ir.config_parameter"].sudo()
        self.Mail = self.env["mail.mail"]

    def _mails_for(self, review):
        return self.Mail.search(
            [("model", "=", "wms.relay.review"), ("res_id", "=", review.id)]
        )

    def _stagnating_pallet(self, days):
        pallet, _package = self._place_pallet(self.reception)
        pallet.wms_relay_entered_at = datetime.now() - timedelta(days=days)
        return pallet

    # ── Le seuil ─────────────────────────────────────────────────────────

    def test_default_threshold_is_two_days(self):
        """Sans réglage, le délai livré reste celui d'avant cette tâche."""
        self.assertEqual(self.Review._wms_stagnation_days(), 2)

    def test_threshold_read_from_parameter(self):
        self.Params.set_str(self.Review.STAGNATION_DAYS_PARAM, "5")
        self.assertEqual(self.Review._wms_stagnation_days(), 5)

    def test_unusable_threshold_falls_back_to_default(self):
        """Un zéro rendrait stagnante toute palette dès son entrée."""
        for unusable in ("0", "-3", "", "deux"):
            self.Params.set_str(self.Review.STAGNATION_DAYS_PARAM, unusable)
            self.assertEqual(
                self.Review._wms_stagnation_days(),
                2,
                f"seuil illisible « {unusable} » : repli attendu sur 2 jours",
            )

    def test_review_freezes_the_threshold_in_force(self):
        """Un seuil déplacé plus tard ne réécrit pas ce qu'on a signalé hier."""
        self.Params.set_str(self.Review.STAGNATION_DAYS_PARAM, "3")
        review = self._own_review(self.Review.action_run_daily_review())
        self.assertEqual(review.stagnation_threshold_days, 3)

        self.Params.set_str(self.Review.STAGNATION_DAYS_PARAM, "9")
        self.assertEqual(
            review.stagnation_threshold_days,
            3,
            "la revue garde le seuil sous lequel elle a conclu",
        )

    # ── Les destinataires ────────────────────────────────────────────────

    def test_recipients_default_to_company_partner(self):
        """Sans destinataire réglé, l'alerte ne tombe pas dans le vide."""
        self.Params.set_str(self.Review.STAGNATION_RECIPIENTS_PARAM, "")
        self.assertEqual(
            self.Review._wms_stagnation_recipients(), self.env.company.partner_id
        )

    def test_recipients_read_from_parameter(self):
        # Des utilisateurs internes : le réglage est commun aux sociétés, un
        # contact sans utilisateur n'est borné par aucune et ne reçoit rien.
        chef = new_test_user(self.env, login="chef_entrepot_relais").partner_id
        adjoint = new_test_user(self.env, login="adjoint_relais").partner_id
        lone = self.env["res.partner"].create({"name": "Boîte sans compte"})
        self.Params.set_str(
            self.Review.STAGNATION_RECIPIENTS_PARAM,
            f"{chef.id}, {adjoint.id}, {lone.id}",
        )
        self.assertEqual(
            self.Review._wms_stagnation_recipients(), chef | adjoint
        )

    # ── L'alerte ─────────────────────────────────────────────────────────

    def test_alert_sent_when_a_pallet_stagnates(self):
        chef = new_test_user(
            self.env, login="chef_alerte_relais", email="chef@example.com"
        ).partner_id
        self.Params.set_str(self.Review.STAGNATION_RECIPIENTS_PARAM, str(chef.id))
        self._stagnating_pallet(days=4)

        review = self._own_review(self.Review.action_run_daily_review())

        mails = self._mails_for(review)
        self.assertEqual(len(mails), 1, "une alerte par revue qui relève une stagnation")
        self.assertIn(chef, mails.recipient_ids)
        self.assertIn(self.reception.display_name, mails.body_html)
        self.assertIn(">4<", mails.body_html.replace(" ", ""))

    def test_alert_silent_without_stagnation(self):
        """Une alerte quotidienne systématique cesse d'être lue."""
        self._stagnating_pallet(days=0)

        review = self._own_review(self.Review.action_run_daily_review())

        self.assertFalse(self._mails_for(review))

    def test_threshold_governs_the_alert(self):
        self._stagnating_pallet(days=4)

        self.Params.set_str(self.Review.STAGNATION_DAYS_PARAM, "5")
        under = self._own_review(self.Review.action_run_daily_review())
        self.assertFalse(
            self._mails_for(under), "4 jours sous un seuil de 5 : rien à signaler"
        )
        self.assertFalse(under.wms_stagnating_lines())

        # Une revue par jour : le seuil déplacé joue à la revue du lendemain.
        self.Params.set_str(self.Review.STAGNATION_DAYS_PARAM, "3")
        over = self._own_review(
            self.Review._wms_run_daily_review(date=under.date + timedelta(days=1))
        )
        self.assertTrue(
            self._mails_for(over), "4 jours au-delà d'un seuil de 3 : alerte attendue"
        )
        self.assertTrue(over.wms_stagnating_lines())

    def test_empty_zones_never_raise_an_alert(self):
        """Une zone relais vide a un âge de 0 : elle ne stagne pas."""
        review = self._own_review(self.Review.action_run_daily_review())
        self.assertTrue(review.line_ids, "les zones vides sont bien passées en revue")
        self.assertFalse(review.wms_stagnating_lines())
        self.assertFalse(self._mails_for(review))

    def test_review_survives_a_deleted_template(self):
        """Le cron reste exploitable si la donnée modèle a été supprimée."""
        self._stagnating_pallet(days=4)
        self.env.ref("wms_relay_zone.mail_template_relay_stagnation").unlink()

        review = self._own_review(self.Review.action_run_daily_review())

        self.assertEqual(review._wms_notify_stagnation(), 0)
        self.assertTrue(review.line_ids)

    # ── L'écran de réglages ──────────────────────────────────────────────

    def test_settings_roundtrip(self):
        chef = new_test_user(self.env, login="chef_reglage_relais").partner_id
        settings = self.env["res.config.settings"].create(
            {
                "wms_relay_stagnation_days": 7,
                "wms_relay_stagnation_recipient_ids": [(6, 0, chef.ids)],
            }
        )
        settings.set_values()

        self.assertEqual(self.Review._wms_stagnation_days(), 7)
        self.assertEqual(self.Review._wms_stagnation_recipients(), chef)
        reread = self.env["res.config.settings"].create({}).get_values()
        self.assertEqual(reread["wms_relay_stagnation_days"], 7)

    def test_settings_reject_a_non_positive_threshold(self):
        with self.assertRaises(ValidationError):
            self.env["res.config.settings"].create(
                {"wms_relay_stagnation_days": 0}
            )


class TestRelayStagnationActivity(TestWmsRelayZoneBase):
    """Une palette qui stagne laisse une activité ouverte au chef d'entrepôt,
    jusqu'à ce qu'elle quitte la zone relais (décision du 11 octobre 2026)."""

    LOGGER = "odoo.addons.wms_relay_zone.models.wms_relay_review"

    def setUp(self):
        super().setUp()
        self.Review = self.env["wms.relay.review"]
        self.Params = self.env["ir.config_parameter"].sudo()
        self.activity_type = self.env.ref(
            "wms_relay_zone.mail_activity_type_relay_stagnation"
        )
        self.chef = new_test_user(
            self.env,
            login="chef_relais",
            groups="stock.group_stock_manager",
            email="chef.relais@example.com",
        )
        self.Params.set_str(
            self.Review.STAGNATION_RECIPIENTS_PARAM, str(self.chef.partner_id.id)
        )
        self.warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )

    def _stagnating_pallet(self, days):
        pallet, package = self._place_pallet(self.reception)
        pallet.wms_relay_entered_at = datetime.now() - timedelta(days=days)
        return pallet, package

    def _open_activities(self, pallet):
        return self.env["mail.activity"].search(
            [
                ("res_model", "=", "wms.pallet"),
                ("res_id", "=", pallet.id),
                ("activity_type_id", "=", self.activity_type.id),
            ]
        )

    def _transfer_out(self, destination):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_internal").id,
                "location_id": self.reception.id,
                "location_dest_id": destination.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 10.0,
                "location_id": self.reception.id,
                "location_dest_id": destination.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")

    def test_stagnating_pallet_gets_one_activity_for_the_recipient(self):
        pallet, _package = self._stagnating_pallet(days=4)

        self.Review.action_run_daily_review()

        activity = self._open_activities(pallet)
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity.user_id, self.chef)

    def test_pallet_under_threshold_gets_no_activity(self):
        pallet, _package = self._stagnating_pallet(days=1)

        self.Review.action_run_daily_review()

        self.assertFalse(self._open_activities(pallet))

    def test_assignee_falls_back_to_warehouse_partner_user(self):
        """Destinataire sans utilisateur interne : le responsable de l'entrepôt."""
        no_user = self.env["res.partner"].create({"name": "Contact sans compte"})
        self.Params.set_str(self.Review.STAGNATION_RECIPIENTS_PARAM, str(no_user.id))
        responsable = new_test_user(
            self.env, login="resp_entrepot", groups="stock.group_stock_manager"
        )
        self.warehouse.partner_id = responsable.partner_id
        pallet, _package = self._stagnating_pallet(days=4)

        self.Review.action_run_daily_review()

        self.assertEqual(self._open_activities(pallet).user_id, responsable)

    def test_second_review_adds_no_activity(self):
        pallet, _package = self._stagnating_pallet(days=4)

        review = self._own_review(self.Review.action_run_daily_review())
        # Le lendemain : le même jour, la revue déjà passée est rendue telle quelle.
        self.Review._wms_run_daily_review(date=review.date + timedelta(days=1))

        self.assertEqual(len(self._open_activities(pallet)), 1)

    def test_leaving_the_zone_closes_the_activity(self):
        pallet, _package = self._stagnating_pallet(days=4)
        self.Review.action_run_daily_review()
        self.assertTrue(self._open_activities(pallet))
        landing = self.env["stock.location"].create(
            {"name": "Chambre E", "usage": "internal", "location_id": self.stock.id}
        )

        self._transfer_out(landing)

        self.assertFalse(self._open_activities(pallet))
        self.assertTrue(
            any(
                landing.display_name in (message.body or "")
                for message in pallet.message_ids
            ),
            "la clôture nomme l'emplacement où la palette est partie",
        )

    def test_activity_closed_by_hand_is_recreated(self):
        pallet, _package = self._stagnating_pallet(days=4)
        review = self._own_review(self.Review.action_run_daily_review())
        self._open_activities(pallet).action_feedback(feedback="vu")
        self.assertFalse(self._open_activities(pallet))

        # La revue suivante est celle du lendemain : une par jour.
        self.Review._wms_run_daily_review(date=review.date + timedelta(days=1))

        self.assertEqual(len(self._open_activities(pallet)), 1)

    def test_no_assignee_logs_and_still_sends_the_email(self):
        no_user = self.env["res.partner"].create(
            {"name": "Contact sans compte", "email": "contact@example.com"}
        )
        self.Params.set_str(self.Review.STAGNATION_RECIPIENTS_PARAM, str(no_user.id))
        self.warehouse.partner_id = self.env["res.partner"].create(
            {"name": "Entrepôt sans compte"}
        )
        pallet, _package = self._stagnating_pallet(days=4)

        with self.assertLogs(self.LOGGER, "WARNING") as logs:
            review = self._own_review(self.Review.action_run_daily_review())

        self.assertFalse(self._open_activities(pallet))
        self.assertTrue(
            any("activit" in line for line in logs.output),
            "l'activité non créée est signalée au journal",
        )
        mails = self.env["mail.mail"].search(
            [("model", "=", "wms.relay.review"), ("res_id", "=", review.id)]
        )
        self.assertEqual(len(mails), 1)
        # Un contact sans compte n'est borné par aucune société : l'alerte
        # part au contact de la société.
        self.assertEqual(mails.recipient_ids, self.env.company.partner_id)
