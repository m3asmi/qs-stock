# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une seule alerte DLC (décision du 11 octobre 2026).

Un seuil en jours réglé dans les paramètres, les seules palettes encore en
stock, une activité par lot ouverte jusqu'à son traitement, et le contrôle de
traçabilité manquante lancé par la même tâche planifiée.
"""

import importlib.util
from datetime import timedelta

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools.misc import file_path, format_date

from .test_wms_stock_snapshot import SnapshotFixtureMixin, _wms_category_vals

DAYS_KEY = "wms_stock_snapshot.dlc_alert_days"


# at_install, comme les tests de traçabilité de wms_pallet : en post_install,
# wms_reception_control change le domaine de la traçabilité manquante.
@tagged("at_install", "-post_install")
class TestDlcAlertSingle(SnapshotFixtureMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.product_dlc = cls.env["product.product"].create(
            {
                "name": "Article alerte DLC unique",
                "type": "consu",
                "tracking": "lot",
                "use_expiration_date": True,
                "categ_id": cls.product.categ_id.id,
                **_wms_category_vals(cls.env, xmlid="wms_onssa_ma.cat_paoa_04"),
            }
        )
        cls.alert_type = cls.Snapshot._dlc_alert_type()

    def _set_days(self, value):
        self.env["ir.config_parameter"].sudo().set_str(DAYS_KEY, value)

    def _open_activities(self, lot):
        return self.env["mail.activity"].search(
            [
                ("res_model", "=", "stock.lot"),
                ("res_id", "=", lot.id),
                ("activity_type_id", "=", self.alert_type.id),
            ]
        )

    def _mails(self, lot):
        return self.env["mail.mail"].search(
            [("model", "=", "stock.lot"), ("res_id", "=", lot.id)]
        )

    # 1. Le seuil réglé gouverne les lots alertés
    def test_the_threshold_defaults_to_seven_days(self):
        self.assertEqual(self.Snapshot._dlc_alert_days(), 7)
        for unusable in ("", "abc", "0", "-3"):
            with self.subTest(value=unusable):
                self._set_days(unusable)
                self.assertEqual(self.Snapshot._dlc_alert_days(), 7)

    def test_a_huge_threshold_falls_back_to_seven_days(self):
        """Au-delà de dix ans, le seuil est inutilisable : la date déborderait."""
        self._set_days("3650")
        self.assertEqual(self.Snapshot._dlc_alert_days(), 3650)
        for huge in ("3651", "2147483647"):
            with self.subTest(value=huge):
                self._set_days(huge)
                self.assertEqual(self.Snapshot._dlc_alert_days(), 7)
                self.Snapshot.action_run_dlc_alert()
        with self.assertRaises(ValidationError):
            self.env["res.config.settings"].create({"wms_dlc_alert_days": 3651})

    def test_the_threshold_setting_governs_the_alerted_lots(self):
        soon = self._wms_dlc_lot(self.product_dlc, "LOT-SEUIL-J5", 5)
        later = self._wms_dlc_lot(self.product_dlc, "LOT-SEUIL-J10", 10)
        expired = self._wms_dlc_lot(self.product_dlc, "LOT-SEUIL-PERIME", -4)
        self.Snapshot.action_run_dlc_alert()
        self.assertTrue(self._open_activities(soon))
        self.assertTrue(self._open_activities(expired), "un lot périmé est alerté")
        self.assertFalse(self._open_activities(later), "J+10 au-delà de sept jours")

        self._set_days("12")
        self.Snapshot.action_run_dlc_alert()
        self.assertTrue(self._open_activities(later))

    def test_dlc_alert_lines_stop_before_the_threshold_day(self):
        """J+N is excluded, while J+N-1 and expired DLCs are included."""
        self._set_days("7")
        today = self.Snapshot._wms_snapshot_today()
        before = self._wms_dlc_lot(self.product_dlc, "LOT-SEUIL-J6", 1)
        at_horizon = self._wms_dlc_lot(self.product_dlc, "LOT-SEUIL-J7", 1)
        expired = self._wms_dlc_lot(self.product_dlc, "LOT-SEUIL-EXPIRE", 1)
        for lot, expiry in (
            (before, today + timedelta(days=6)),
            (at_horizon, today + timedelta(days=7)),
            (expired, today - timedelta(days=1)),
        ):
            self.env["wms.pallet.lot"].search([("lot_id", "=", lot.id)]).expiry_date = expiry

        lines = self.Snapshot._dlc_alert_lines(
            [("lot_id", "in", (before | at_horizon | expired).ids)]
        )
        self.assertEqual(set(lines.lot_id.ids), {before.id, expired.id})

    def test_the_inventory_settings_show_the_threshold(self):
        arch = etree.fromstring(
            self.env["res.config.settings"].get_view(view_type="form")["arch"]
        )
        self.assertTrue(
            arch.xpath("//app[@name='stock']//field[@name='wms_dlc_alert_days']")
        )
        self.assertEqual(self.env["res.config.settings"].create({}).wms_dlc_alert_days, 7)
        form = Form(self.env["res.config.settings"])
        form.wms_dlc_alert_days = 15
        form.save().execute()
        self.assertEqual(self.Snapshot._dlc_alert_days(), 15)

    def test_a_lot_of_an_announced_pallet_is_not_alerted(self):
        """Une palette annoncée (brouillon) n'est pas en stock : pas d'alerte."""
        announced = self._wms_dlc_lot(
            self.product_dlc, "LOT-ANNONCE", 2, state="draft"
        )
        self.assertNotIn(
            announced, self.Snapshot._dlc_alert_lines().mapped("lot_id")
        )
        self.Snapshot.action_run_dlc_alert()
        self.assertFalse(self._open_activities(announced))
        self.assertFalse(self._mails(announced))

    # 2. Un lot dont toutes les palettes sont sorties ou épuisées n'est pas alerté
    def test_a_lot_without_pallet_in_stock_is_not_alerted(self):
        shipped = self._wms_dlc_lot(
            self.product_dlc, "LOT-EXPEDIE", 2, state="shipped"
        )
        depleted = self._wms_dlc_lot(
            self.product_dlc, "LOT-EPUISE", 2, state="depleted"
        )
        bare = self.env["stock.lot"].create(
            {
                "name": "LOT-SANS-PALETTE",
                "product_id": self.product_dlc.id,
                "expiration_date": "2000-01-01 00:00:00",
            }
        )
        self.Snapshot.action_run_dlc_alert()
        for lot in shipped | depleted | bare:
            with self.subTest(lot=lot.name):
                self.assertFalse(self._open_activities(lot))
                self.assertFalse(self._mails(lot))

    def test_a_lot_with_one_pallet_still_in_stock_is_alerted(self):
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-MIXTE", 2, state="shipped")
        other = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product_dlc.id,
                "carton_qty": 5,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "lot_line_ids": [
                    (0, 0, {"lot_id": lot.id, "expiry_date": "2000-01-01", "carton_qty": 5})
                ],
            }
        )
        self._wms_store_pallet(other)
        self.Snapshot.action_run_dlc_alert()
        activity = self._open_activities(lot)
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity.date_deadline, other.lot_line_ids.expiry_date)

    # 3. Une activité ouverte par lot ; traitée, elle ne revient pas pour la même DLC
    def test_two_runs_leave_one_open_activity_per_lot(self):
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-DEUX-PASSAGES", 3)
        self.Snapshot.action_run_dlc_alert()
        self.Snapshot.action_run_dlc_alert()
        self.assertEqual(len(self._open_activities(lot)), 1)

    def test_a_handled_activity_is_not_recreated_for_the_same_date(self):
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-TRAITE", 3)
        self.Snapshot.action_run_dlc_alert()
        self._open_activities(lot).action_feedback(feedback="Rotation faite")
        mails_before = len(self._mails(lot))
        self.Snapshot.action_run_dlc_alert()
        self.assertFalse(self._open_activities(lot))
        self.assertEqual(len(self._mails(lot)), mails_before, "aucun nouveau courriel")

        # Une nouvelle DLC sur le lot relance l'alerte.
        line = self.env["wms.pallet.lot"].search([("lot_id", "=", lot.id)])
        line.expiry_date -= timedelta(days=1)
        self.Snapshot.action_run_dlc_alert()
        self.assertEqual(len(self._open_activities(lot)), 1)
        self.assertEqual(len(self._mails(lot)), mails_before + 1)

    def test_a_rescheduled_then_handled_activity_is_not_recreated(self):
        """Reporter l'échéance avant de traiter ne change pas la DLC alertée."""
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-REPORTE", 3)
        self.Snapshot.action_run_dlc_alert()
        activity = self._open_activities(lot)
        activity.date_deadline += timedelta(days=5)
        activity.action_feedback(feedback="Traité après report")
        mails_before = len(self._mails(lot))
        self.Snapshot.action_run_dlc_alert()
        self.assertFalse(self._open_activities(lot))
        self.assertEqual(len(self._mails(lot)), mails_before, "aucun nouveau courriel")

    def test_an_activity_open_before_the_upgrade_is_not_recreated_once_handled(self):
        """Une activité ouverte avant la mise à jour : la DLC alertée est notée au passage."""
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-AVANT-MAJ", 3)
        self.Snapshot.action_run_dlc_alert()
        lot._wms_dlc_write_alerts(False)
        self.Snapshot.action_run_dlc_alert()
        self.assertEqual(len(self._open_activities(lot)), 1, "adoptée, pas recréée")
        self._open_activities(lot).action_feedback(feedback="Traité")
        mails_before = len(self._mails(lot))
        self.Snapshot.action_run_dlc_alert()
        self.assertFalse(self._open_activities(lot))
        self.assertEqual(len(self._mails(lot)), mails_before)

    def test_an_open_activity_is_adopted_by_a_migrated_record(self):
        """Après 20.0.2.3.0, la note d'une société porte une DLC sans activité ;
        l'activité ouverte d'avant la mise à jour est adoptée, sans recréer."""
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-ADOPTEE-MIGREE", 3)
        self.Snapshot.action_run_dlc_alert()
        expiry = lot.wms_dlc_alerts[str(self.env.company.id)]["expiry"]
        activity = self._open_activities(lot)
        lot._wms_dlc_write_alerts(
            {str(self.env.company.id): {"expiry": expiry, "activity": False}}
        )
        self.Snapshot.action_run_dlc_alert()
        self.assertEqual(self._open_activities(lot), activity)
        self.assertEqual(
            lot.wms_dlc_alerts[str(self.env.company.id)],
            {"expiry": expiry, "activity": activity.id},
        )

    def test_the_upgrade_keeps_the_alerted_expiry_and_names_the_company(self):
        """20.0.2.3.0 : la DLC alertée, une date par lot, devient celle de la
        société du lot ; le modèle de courriel, en noupdate, cesse de nommer la
        société de l'utilisateur de la tâche. Rejouable."""
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-MIGRATION-SOCIETE", 3)
        expiry = self.env["wms.pallet.lot"].search([("lot_id", "=", lot.id)]).expiry_date
        cr = self.env.cr
        # La colonne de l'ancien champ, que la mise à jour laisse en base.
        cr.execute(
            "ALTER TABLE stock_lot ADD COLUMN IF NOT EXISTS wms_dlc_alerted_expiry date"
        )
        cr.execute(
            "UPDATE stock_lot SET wms_dlc_alerted_expiry = %s WHERE id = %s",
            [expiry, lot.id],
        )
        template = self.env.ref("wms_stock_snapshot.mail_template_dlc_alert")
        old_subject = "[{{ user.company_id.name }}] DLC proche : lot {{ object.name }}"
        template.subject = old_subject
        template.body_html = '<p>— <t t-out="user.company_id.name"/></p>'
        self.env.flush_all()

        spec = importlib.util.spec_from_file_location(
            "wms_stock_snapshot_post_migrate_20_0_2_3_0",
            file_path("wms_stock_snapshot/migrations/20.0.2.3.0/post-migrate.py"),
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.migrate(cr, "20.0.2.2.0")
        migration.migrate(cr, "20.0.2.2.0")  # rejouable
        self.env.invalidate_all()

        self.assertEqual(
            lot.wms_dlc_alerts,
            {str(self.env.company.id): {"expiry": str(expiry), "activity": False}},
        )
        self.assertNotEqual(template.subject, old_subject)
        self.assertNotIn('t-out="user.company_id.name"', str(template.body_html))
        for text in (template.subject, str(template.body_html)):
            self.assertIn("wms_dlc_company_name", text)
        self.assertIn("Bonjour", str(template.body_html), "le corps entier rechargé")
        # La DLC déjà alertée ne l'est pas de nouveau.
        self.Snapshot.action_run_dlc_alert()
        self.assertFalse(self._open_activities(lot))
        self.assertFalse(self._mails(lot))

    # 4. Le courriel ne part qu'à la création de l'activité
    def test_the_email_leaves_only_with_the_activity(self):
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-COURRIEL", 1)
        self.Snapshot.action_run_dlc_alert()
        self.assertEqual(len(self._mails(lot)), 1)
        self.Snapshot.action_run_dlc_alert()
        self.assertEqual(len(self._mails(lot)), 1)

    def test_the_email_shows_the_line_expiry_and_the_threshold(self):
        """Le lot n'a pas de DLC propre : seule la ligne de palette en porte une."""
        self._set_days("12")
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-COURRIEL-LIGNE", 10)
        lot.expiration_date = False
        expiry = self.env["wms.pallet.lot"].search([("lot_id", "=", lot.id)]).expiry_date
        self.Snapshot.action_run_dlc_alert()
        body = str(self._mails(lot).body_html)
        self.assertIn(format_date(self.env, expiry), body)
        self.assertIn("12 jours", body)
        self.assertNotIn("7 jours", body)
        self.assertNotIn("plus de date", body)

    def test_the_activity_summary_reads_the_date_in_the_user_language(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        lot = self._wms_dlc_lot(self.product_dlc, "LOT-RESUME-FR", 3)
        expiry = self.env["wms.pallet.lot"].search([("lot_id", "=", lot.id)]).expiry_date
        self.Snapshot.with_context(lang="fr_FR").action_run_dlc_alert()
        summary = self._open_activities(lot).summary
        self.assertIn(expiry.strftime("%d/%m/%Y"), summary)
        self.assertNotIn(expiry.isoformat(), summary)

    # 6. Une seule tâche planifiée active lance le contrôle de traçabilité
    def test_one_active_cron_runs_the_traceability_check(self):
        pallet_cron = self.env.ref("wms_pallet.ir_cron_missing_traceability_alert")
        dlc_cron = self.env.ref("wms_stock_snapshot.ir_cron_wms_dlc_alert_daily")
        self.assertFalse(pallet_cron.active)
        self.assertTrue(dlc_cron.active)
        crons = self.env["ir.cron"].search([])
        self.assertFalse(
            crons.filtered(lambda c: "_cron_missing_traceability_alert" in (c.code or ""))
        )
        self.assertEqual(
            crons.filtered(lambda c: "action_run_dlc_alert" in (c.code or "")), dlc_cron
        )

    def test_the_dlc_run_runs_the_traceability_check(self):
        owner = self.env["res.partner"].create({"name": "Client traçabilité DLC"})
        package = self.env["stock.package"].create({"name": "TRACE-DLC-UNIQUE"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product_dlc.id,
                "location_id": self.location.id,
                "quantity": 10,
                "package_id": package.id,
            }
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": self.product_dlc.id,
                "carton_qty": 10,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": package.id,
                "state": "stored",
            }
        )
        Pallet = self.env["wms.pallet"]
        self.assertIn(pallet, Pallet.search(Pallet._missing_traceability_domain()))
        types = Pallet._traceability_alert_types()
        self.Snapshot.action_run_dlc_alert()
        self.assertTrue(
            self.env["mail.activity"].search(
                [
                    ("res_model", "=", "wms.pallet"),
                    ("res_id", "=", pallet.id),
                    ("activity_type_id", "in", (types[0] | types[1]).ids),
                ]
            )
        )
