# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

"""Les tâches planifiées datent leur travail du jour local de la société.

`fields.Date.today()` rend la date du serveur, en UTC en production. Dans un
fuseau en avance sur UTC, une tâche lancée entre minuit et l'heure du décalage
datait son relevé ou son alerte de la veille ; le premier du mois, le relevé
mensuel visait alors le mois d'avant le mois révolu, une pièce de facturation
dans le mauvais mois. La borne du jour (``_wms_snapshot_cutoff``) suit le même
fuseau : un mouvement des premières minutes locales du mois nouveau n'entre
pas dans le relevé du mois clos.

L'horloge est gelée au 31 mai 2026, 23 h 30 UTC : il est déjà le 1er juin,
0 h 30, à Casablanca (UTC+1 à cette date selon tzdata 2026c, qui ramène le
Maroc à UTC+0 à partir du 20 septembre 2026 ; une date passée, donc stable).
"""

from datetime import date, datetime, timedelta

from freezegun import freeze_time

from odoo.tests.common import TransactionCase, tagged

from .test_wms_stock_snapshot import SnapshotFixtureMixin, _wms_category_vals

JUSTE_APRES_MINUIT_LOCAL = "2026-05-31 23:30:00"
JOUR_LOCAL = date(2026, 6, 1)
JOUR_UTC = date(2026, 5, 31)


# at_install, comme les classes voisines : la fixture `_make_done_picking`
# valide une réception, que les gardes des modules installés après refusent.
@tagged("at_install", "-post_install")
class TestDateLocaleDesTaches(SnapshotFixtureMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.env.company.partner_id.tz = "Africa/Casablanca"

    def test_le_jour_local_est_celui_de_la_societe(self):
        with freeze_time(JUSTE_APRES_MINUIT_LOCAL):
            self.assertEqual(self.Snapshot._wms_snapshot_today(), JOUR_LOCAL)

    def test_sans_fuseau_de_societe_le_fuseau_de_l_utilisateur(self):
        self.env.company.partner_id.tz = False
        self.env.user.tz = "Africa/Casablanca"
        with freeze_time(JUSTE_APRES_MINUIT_LOCAL):
            self.assertEqual(self.Snapshot._wms_snapshot_today(), JOUR_LOCAL)

    def test_sans_aucun_fuseau_la_date_utc(self):
        self.env.company.partner_id.tz = False
        self.env.user.tz = False
        with freeze_time(JUSTE_APRES_MINUIT_LOCAL):
            self.assertEqual(self.Snapshot._wms_snapshot_today(), JOUR_UTC)

    def test_le_releve_mensuel_du_1er_vise_le_mois_revolu_local(self):
        """Lancé le 1er juin à 0 h 30 locale, il date du 31 mai."""
        with freeze_time("2026-05-25"):
            self._make_done_picking(10.0)
        with freeze_time(JUSTE_APRES_MINUIT_LOCAL):
            self.Snapshot.action_run_monthly_snapshot()
        lignes = self.Snapshot.search([("snapshot_type", "=", "monthly")])
        self.assertTrue(lignes, "le relevé mensuel doit exister")
        self.assertEqual(set(lignes.mapped("date")), {date(2026, 5, 31)})

    def test_la_borne_du_jour_est_minuit_local(self):
        """Fin du 31 mai à Casablanca (UTC+1) : 22:59:59 UTC naïf."""
        self.assertEqual(
            self.Snapshot._wms_snapshot_cutoff(JOUR_UTC),
            datetime(2026, 5, 31, 22, 59, 59),
        )

    def test_sans_aucun_fuseau_la_borne_reste_minuit_utc(self):
        self.env.company.partner_id.tz = False
        self.env.user.tz = False
        self.assertEqual(
            self.Snapshot._wms_snapshot_cutoff(JOUR_UTC),
            datetime(2026, 5, 31, 23, 59, 59),
        )

    def test_un_mouvement_du_mois_nouveau_n_entre_pas_au_releve_clos(self):
        """Reçu le 1er juin à 0 h 10 locale, il n'est pas dans le relevé de mai."""
        with freeze_time("2026-05-25"):
            self._make_done_picking(10.0)
        with freeze_time("2026-05-31 23:10:00"):
            self._make_done_picking(5.0)
        with freeze_time(JUSTE_APRES_MINUIT_LOCAL):
            self.Snapshot.action_run_monthly_snapshot()
        lignes = self.Snapshot.search([("snapshot_type", "=", "monthly")])
        self.assertEqual(set(lignes.mapped("date")), {date(2026, 5, 31)})
        self.assertEqual(sum(lignes.mapped("qty")), 10.0)

    def test_le_releve_quotidien_porte_le_jour_local(self):
        with freeze_time("2026-05-25"):
            self._make_done_picking(10.0)
        with freeze_time(JUSTE_APRES_MINUIT_LOCAL):
            self.Snapshot.action_run_daily_snapshot()
        lignes = self.Snapshot.search([("snapshot_type", "=", "daily")])
        self.assertTrue(lignes, "le relevé quotidien doit exister")
        self.assertEqual(set(lignes.mapped("date")), {JOUR_LOCAL})

    def test_l_horizon_dlc_part_du_jour_local(self):
        """À 0 h 30 locale, J+N-1 est alerté et J+N est exclu."""
        produit = self.env["product.product"].create(
            {
                "name": "Article DLC fuseau",
                "type": "consu",
                "tracking": "lot",
                "use_expiration_date": True,
                "categ_id": self.product.categ_id.id,
                **_wms_category_vals(self.env, xmlid="wms_onssa_ma.cat_paoa_04"),
            }
        )
        jours = self.Snapshot._dlc_alert_days()
        # J+N-1 local est exactement J+N UTC à cette heure : un calcul fondé
        # sur le jour UTC exclurait la ligne, contrairement au jour local.
        self.assertEqual(
            JOUR_LOCAL + timedelta(days=jours - 1),
            JOUR_UTC + timedelta(days=jours),
        )
        with freeze_time(JUSTE_APRES_MINUIT_LOCAL):
            lot = self._wms_dlc_lot(produit, "LOT-FUSEAU", jours)
            ligne = self.env["wms.pallet.lot"].search([("lot_id", "=", lot.id)])
            # La fixture date la DLC du jour UTC ; elle est reposée au jour
            # local + seuil - 1, la dernière date que l'alerte couvre.
            ligne.expiry_date = JOUR_LOCAL + timedelta(days=jours - 1)
            self.assertIn(ligne, self.Snapshot._dlc_alert_lines())
            ligne.expiry_date = JOUR_LOCAL + timedelta(days=jours)
            self.assertNotIn(ligne, self.Snapshot._dlc_alert_lines())
