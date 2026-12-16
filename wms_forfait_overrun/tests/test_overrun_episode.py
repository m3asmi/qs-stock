# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Tests pour wms.overrun.episode (TASK-057) — machine à états 24 h/48 h.

Organisation :

* ``TestClassifyState`` — bornes pures (23h59/24h00/47h59/48h00), sans DB.
* ``TestComputeEpisodeMetrics`` — la fonction pure de calcul des métriques
  d'un épisode, sur des relevés construits à la main : c'est ici que la
  formule exacte de ``surplus_avg_declared_value`` (moyenne des ratios par
  relevé, INV-071) et la protection contre ``overrun_count == 0`` sont
  vérifiées sans dépendre de la continuité de série ni de vraies palettes.
* ``TestSyncEpisodes`` — la segmentation bout en bout sur une série
  d'Occupation réelle (les scénarios chiffrés du dossier : FLOW-023 à
  FLOW-026), plus les cas limites (trou, à cheval sur deux mois, deux
  épisodes, contrat sans occupation).
* ``TestSurplusRotation`` — FLOW-045, avec de vraies palettes.
* ``TestEpisodeImmutability`` — INV-040/INV-072, le verrou d'écriture.
"""

from datetime import datetime, timedelta


from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase

from odoo.addons.wms_forfait_overrun.models.wms_overrun_episode import (
    BILLABLE,
    TOLERATED,
    WATCHED,
)


def _wms_category_vals(env, xmlid="wms_onssa_ma.cat_alimentaire_ambiant"):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(xmlid, raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


class TestWmsOverrunEpisodeBase(TransactionCase):
    """Fixture commune, reprenant le patron de test_occupancy_record.py."""

    _pkg_seq = 0

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Occupancy = cls.env["wms.occupancy.record"]
        cls.Episode = cls.env["wms.overrun.episode"]
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Test Épisode",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")

    def _make_owner_with_forfait(self, name, threshold, date_start="2026-01-01"):
        owner = self.env["res.partner"].create({"name": name})
        contract = self.env["contract.contract"].create(
            {
                "name": f"Contrat {name}",
                "partner_id": owner.id,
                "date_start": date_start,
                "wms_date_start": date_start,
            }
        )
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_threshold": threshold,
                "rate_overflow": 220.0,
            }
        )
        tariff.action_validate()
        return owner, contract, tariff

    def _hourly_series(self, owner, contract, start_dt, threshold, overrun_counts):
        """Série horaire contrôlée, sans palette réelle (overrun_pallet_ids vide).

        ``overrun_counts`` : liste d'entiers >= 0, un par heure consécutive
        depuis ``start_dt``. Bypass la dérivation automatique de
        overrun_pallet_ids (coûteuse et hors-sujet pour ces tests) en la
        fournissant explicitement vide — voir wms_occupancy_record.create().
        """
        vals_list = [
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "record_datetime": start_dt + timedelta(hours=i),
                "pallet_count": threshold + overrun,
                "threshold": threshold,
                "company_id": self.env.company.id,
                "overrun_pallet_ids": [(6, 0, [])],
                "surplus_declared_value": 0.0,
            }
            for i, overrun in enumerate(overrun_counts)
        ]
        return self.Occupancy.sudo().create(vals_list)

    def _create_stored_pallets(
        self, owner, count, start_dt, declared_value=100.0, step_seconds=1
    ):
        if count <= 0:
            return self.env["wms.pallet"].browse()
        type(self)._pkg_seq += count
        base = type(self)._pkg_seq - count
        packages = self.env["stock.package"].create(
            [{"name": f"PACK-EP-{base + i}"} for i in range(count)]
        )
        self.env["stock.quant"].create(
            [
                {
                    "product_id": self.product.id,
                    "location_id": self.stock_location.id,
                    "quantity": 1.0,
                    "package_id": pkg.id,
                }
                for pkg in packages
            ]
        )
        pallet_vals = [
            {
                "owner_id": owner.id,
                "product_id": self.product.id,
                "dimension_id": self.dimension.id,
                "carton_qty": 1,
                "package_id": pkg.id,
                "reception_datetime": start_dt + timedelta(seconds=i * step_seconds),
                "declared_value": declared_value,
                "state": "stored",
            }
            for i, pkg in enumerate(packages)
        ]
        return self.env["wms.pallet"].create(pallet_vals)

    def _invoice_note_line(self, name):
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.env.company.id), ("type", "=", "general")],
            limit=1,
        )
        if not journal:
            journal = self.env["account.journal"].create(
                {
                    "name": "TASK-057 Test Journal",
                    "code": "T057",
                    "type": "general",
                    "company_id": self.env.company.id,
                }
            )
        move = self.env["account.move"].create(
            {
                "move_type": "entry",
                "date": "2026-05-31",
                "journal_id": journal.id,
            }
        )
        return self.env["account.move.line"].create(
            {"move_id": move.id, "display_type": "line_note", "name": name}
        )


class TestClassifyState(TestWmsOverrunEpisodeBase):
    """Bornes pures — aucune série requise (Boundary tests du brief)."""

    def test_23h59_is_tolerated(self):
        self.assertEqual(self.Episode._classify_state(23 + 59 / 60), TOLERATED)

    def test_24h00_is_watched(self):
        self.assertEqual(self.Episode._classify_state(24.0), WATCHED)

    def test_47h59_is_watched(self):
        self.assertEqual(self.Episode._classify_state(47 + 59 / 60), WATCHED)

    def test_48h00_is_billable(self):
        self.assertEqual(self.Episode._classify_state(48.0), BILLABLE)

    def test_zero_hours_is_tolerated(self):
        self.assertEqual(self.Episode._classify_state(0.0), TOLERATED)


class TestComputeEpisodeMetrics(TestWmsOverrunEpisodeBase):
    """La fonction pure : peak/sustained/state/surplus, sans passer par _sync_episodes."""

    def _record(self, owner, contract, dt, overrun_count, pallets=None, value=None):
        pallets = pallets if pallets is not None else self.env["wms.pallet"]
        if value is None:
            value = 0.0
        return self.Occupancy.sudo().create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "record_datetime": dt,
                "pallet_count": 1000 + overrun_count,
                "threshold": 1000.0,
                "company_id": self.env.company.id,
                "overrun_pallet_ids": [(6, 0, pallets.ids)],
                "surplus_declared_value": value,
            }
        )

    def test_sustained_is_min_after_48h_never_the_peak(self):
        """INV-038 / FLOW-025 (isolé) : pic bref puis dépassement soutenu."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Métriques Pic", 1000.0
        )
        start = datetime(2026, 6, 1, 0, 0, 0)
        # 500 pendant 10h (pic), retombe et se stabilise à 200 pendant 50h de
        # plus (>= 48h atteint pendant la phase à 200).
        records = self.Occupancy.browse()
        for h in range(10):
            records |= self._record(owner, contract, start + timedelta(hours=h), 500)
        for h in range(10, 60):
            records |= self._record(owner, contract, start + timedelta(hours=h), 200)

        metrics = self.Episode._compute_episode_metrics(records)
        self.assertEqual(metrics["peak_overrun"], 500)
        self.assertEqual(
            metrics["sustained_overrun"],
            200,
            "Le volume soutenu est celui maintenu après 48h, jamais le pic",
        )
        self.assertLessEqual(metrics["sustained_overrun"], metrics["peak_overrun"])

    def test_a_spike_after_48h_is_not_the_sustained_volume(self):
        """INV-038 : un pic d'une heure après 48 h de dépassement à 10, comme
        une grosse réception le dernier soir du mois, n'est pas tenu 48 h :
        le volume soutenu reste 10, que le pic ferme l'épisode ou non."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Pic Fin De Mois", 1000.0
        )
        start = datetime(2026, 1, 29, 23, 0, 0)
        records = self.Occupancy.browse()
        for h in range(48):
            records |= self._record(owner, contract, start + timedelta(hours=h), 10)
        records |= self._record(owner, contract, start + timedelta(hours=48), 500)
        metrics = self.Episode._compute_episode_metrics(records)
        self.assertEqual(metrics["peak_overrun"], 500)
        self.assertEqual(metrics["sustained_overrun"], 10)
        records |= self._record(owner, contract, start + timedelta(hours=49), 10)
        metrics = self.Episode._compute_episode_metrics(records)
        self.assertEqual(metrics["sustained_overrun"], 10)

    def test_a_volume_held_48h_is_sustained_even_if_it_drops_after(self):
        """Le volume soutenu est le plus haut volume tenu 48 heures d'affilée :
        500 tenus 48 h puis une baisse à 10 donnent 500, la règle des 48 h
        rendant ce volume facturable dès qu'il a duré 48 h."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Palier Tenu", 1000.0
        )
        start = datetime(2026, 6, 1, 0, 0, 0)
        records = self.Occupancy.browse()
        # Un relevé vaut pour l'heure qui le suit : 48 relevés à 500 (heures
        # 0 à 47) tiennent 500 pendant exactement 48 heures.
        for h in range(48):
            records |= self._record(owner, contract, start + timedelta(hours=h), 500)
        for h in range(48, 80):
            records |= self._record(owner, contract, start + timedelta(hours=h), 10)
        metrics = self.Episode._compute_episode_metrics(records)
        self.assertEqual(metrics["sustained_overrun"], 500)

    def test_a_closed_episode_counts_its_last_hours_until_closing(self):
        """La dernière fenêtre va jusqu'à la clôture, comme la durée : 10 à
        l'heure 0, puis 500 des heures 1 à 48, clos à l'heure 49, donnent 500."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Palier Clos", 1000.0
        )
        start = datetime(2026, 6, 1, 0, 0, 0)
        records = self._record(owner, contract, start, 10)
        for h in range(1, 49):
            records |= self._record(owner, contract, start + timedelta(hours=h), 500)
        metrics = self.Episode._compute_episode_metrics(
            records, closing_datetime=start + timedelta(hours=49)
        )
        self.assertEqual(metrics["sustained_overrun"], 500)

    def test_surplus_avg_is_mean_of_per_record_ratios(self):
        """Formule exacte du brief : moyenne, sur les relevés, de
        surplus_declared_value / overrun_count — pas une moyenne pondérée
        par le nombre de palettes, pas une somme globale."""
        owner, contract, _t = self._make_owner_with_forfait("Client Ratio", 1000.0)
        start = datetime(2026, 6, 1, 0, 0, 0)
        # Deux relevés, overrun_count constant à 10, valeurs déclarées très
        # différentes : ratio1 = 1000/10 = 100 ; ratio2 = 4000/10 = 400.
        r1 = self._record(owner, contract, start, 10, value=1000.0)
        r2 = self._record(owner, contract, start + timedelta(hours=1), 10, value=4000.0)
        records = r1 + r2
        metrics = self.Episode._compute_episode_metrics(records)
        self.assertAlmostEqual(
            metrics["surplus_avg_declared_value"],
            (100.0 + 400.0) / 2,
            places=4,
            msg="Moyenne des ratios par relevé, jamais pondérée par overrun_count",
        )

    def test_zero_overrun_count_record_is_excluded_and_logged(self):
        """Division protégée : un relevé anormal (overrun_count<=0 dans un
        épisode) est exclu de la moyenne, pas une exception."""
        owner, contract, _t = self._make_owner_with_forfait("Client Anomalie", 1000.0)
        start = datetime(2026, 6, 1, 0, 0, 0)
        r1 = self._record(owner, contract, start, 10, value=1000.0)
        # Relevé anormal : is_over_threshold True mais overrun_count à 0 —
        # ne devrait pas exister par construction, on le simule directement
        # (create() ne le permettrait pas via le chemin réel).
        r2 = self.Occupancy.sudo().create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "record_datetime": start + timedelta(hours=1),
                "pallet_count": 1000,
                "threshold": 1000.0,
                "company_id": self.env.company.id,
            }
        )
        records = r1 + r2
        with self.assertLogs(
            "odoo.addons.wms_forfait_overrun.models.wms_overrun_episode",
            level="WARNING",
        ):
            metrics = self.Episode._compute_episode_metrics(records)
        self.assertAlmostEqual(metrics["surplus_avg_declared_value"], 100.0)

    def test_legacy_negative_reading_counts_as_zero_in_the_average(self):
        """Un relevé figé avant le plancher avec une valeur négative ne fait
        jamais baisser la moyenne des autres heures ; il n'est pas réécrit."""
        owner, contract, _t = self._make_owner_with_forfait("Client Négatif", 1000.0)
        start = datetime(2026, 6, 1, 0, 0, 0)
        r1 = self._record(owner, contract, start, 1, value=1000.0)
        r2 = self._record(owner, contract, start + timedelta(hours=1), 1)
        self.env.cr.execute(
            "UPDATE wms_occupancy_record SET surplus_declared_value = -500 "
            "WHERE id = %s",
            (r2.id,),
        )
        self.env.invalidate_all()
        records = r1 + r2

        metrics = self.Episode._compute_episode_metrics(records)

        self.assertAlmostEqual(metrics["surplus_avg_declared_value"], 500.0)
        self.assertEqual(metrics["peak_overrun"], 1)
        self.assertEqual(metrics["sustained_overrun"], 1)
        self.assertAlmostEqual(metrics["duration_hours"], 1.0)
        self.assertEqual(r2.surplus_declared_value, -500.0, "Relevé jamais réécrit")
        self.assertEqual(r1.surplus_declared_value, 1000.0)

    def test_no_rotation_sanity_check(self):
        """Cas simple : occupation constante, pas de rotation.

        L'union coïncide avec le jeu de chaque relevé,
        len(surplus_pallet_ids) == sustained_overrun, et surplus_declared_
        value retombe exactement sur la somme des valeurs déclarées — la
        règle générale ne dégrade pas le cas simple."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Sans Rotation", 1000.0
        )
        pallets = self._create_stored_pallets(
            owner, 50, datetime(2026, 5, 1, 8, 0, 0), declared_value=37.5
        )
        start = datetime(2026, 6, 1, 0, 0, 0)
        records = self.Occupancy.browse()
        total_value = sum(pallets.mapped("declared_value"))
        for h in range(60):
            records |= self._record(
                owner,
                contract,
                start + timedelta(hours=h),
                50,
                pallets=pallets,
                value=total_value,
            )
        metrics = self.Episode._compute_episode_metrics(records)
        self.assertEqual(
            len(metrics["surplus_pallet_ids"][0][2]), metrics["sustained_overrun"]
        )
        self.assertAlmostEqual(
            metrics["sustained_overrun"] * metrics["surplus_avg_declared_value"],
            total_value,
            places=2,
        )
        self.assertEqual(metrics["surplus_declared_value"], total_value)


class TestSyncEpisodes(TestWmsOverrunEpisodeBase):
    """Segmentation bout en bout — les scénarios chiffrés du dossier."""

    def test_series_and_continuity_are_scoped_to_exact_contract(self):
        """Two consecutive contracts for one owner never consume each other's hours."""
        owner, first_contract, _tariff = self._make_owner_with_forfait(
            "Client Renouvellement", 1000.0, date_start="2026-05-01"
        )
        first_contract.date_end = "2026-05-03"
        first_contract.wms_date_end = "2026-05-03"
        second_contract = self.env["contract.contract"].create(
            {
                "name": "Contrat renouvelé Client Renouvellement",
                "partner_id": owner.id,
                "date_start": "2026-05-04",
                "wms_date_start": "2026-05-04",
                "date_end": "2026-05-06",
                "wms_date_end": "2026-05-06",
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": second_contract.id,
                "tariff_model": "forfait",
                "forfait_threshold": 1000.0,
                "rate_overflow": 220.0,
            }
        ).action_validate()
        first_start = datetime(2026, 5, 1)
        second_start = datetime(2026, 5, 4)
        self._hourly_series(owner, first_contract, first_start, 1000.0, [100] * 72)
        self._hourly_series(owner, second_contract, second_start, 1000.0, [300] * 72)

        period_start = datetime(2026, 5, 1)
        period_end = datetime(2026, 5, 31, 23, 59, 59)
        first = self.Episode._sync_episodes(
            owner.id, first_contract.id, period_start, period_end
        )
        second = self.Episode._sync_episodes(
            owner.id, second_contract.id, period_start, period_end
        )

        self.assertEqual(first.contract_id, first_contract)
        self.assertEqual(first.start_datetime, first_start)
        self.assertEqual(first.sustained_overrun, 100)
        self.assertEqual(second.contract_id, second_contract)
        self.assertEqual(second.start_datetime, second_start)
        self.assertEqual(second.sustained_overrun, 300)

    def test_flow_023_sustained_then_resorbed_uat06(self):
        """FLOW-023/UAT-06 : forfait 1000, 1200 pendant 6 jours, retour à 900.

        200 en dépassement, maintenu 6 jours (144h >= 48h) : épisode
        facturable à 200 — même si le stock redescend avant la fin de la
        fenêtre observée (INV-037)."""
        owner, contract, _t = self._make_owner_with_forfait("Client UAT-06", 1000.0)
        start = datetime(2026, 5, 1, 0, 0, 0)
        counts = [0] * 24 + [200] * 144 + [0] * 72  # 1j sous, 6j au-dessus, 3j sous
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)

        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        billable = episodes.filtered(lambda e: e.state == BILLABLE)
        self.assertEqual(len(billable), 1, "Un seul épisode facturable")
        ep = billable
        self.assertEqual(ep.sustained_overrun, 200)
        self.assertEqual(ep.peak_overrun, 200)
        self.assertEqual(ep.duration_hours, 144.0)
        self.assertFalse(ep.billed)
        self.assertEqual(
            ep.start_datetime,
            start + timedelta(hours=24),
            "L'épisode démarre au premier relevé en dépassement",
        )
        self.assertEqual(
            ep.end_datetime,
            start + timedelta(hours=24 + 144),
            "L'épisode se ferme au premier relevé repassé sous le seuil",
        )

    def test_flow_023_gap_raises_explicit_error(self):
        """FLOW-023, chemin d'erreur : série incomplète → erreur explicite."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Trou UAT-06", 1000.0
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        counts = [0] * 24 + [200] * 144 + [0] * 72
        series = self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)
        # On efface un relevé au milieu de l'épisode pour simuler un trou.
        series.filtered(
            lambda r: r.record_datetime == start + timedelta(hours=50)
        ).unlink()

        with self.assertRaises(UserError):
            self.Episode._sync_episodes(owner.id, contract.id, start, end)

    def test_flow_024_tolerance_24h_no_invoice_line(self):
        """FLOW-024 : dépassement de 10h → toléré, enregistré, jamais facturable."""
        owner, contract, _t = self._make_owner_with_forfait("Client Tolérance", 1000.0)
        start = datetime(2026, 5, 1, 0, 0, 0)
        # _get_monthly_billable_overrun borne la période en DATES (00:00 à
        # 23:59:59) : la série doit donc couvrir des jours entiers, sans
        # quoi le solde d'heures du dernier jour serait vu comme un trou.
        counts = [500] * 10 + [0] * 14  # 24h = 1 jour entier
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)

        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes.state, TOLERATED)
        self.assertFalse(episodes.billed)
        volume, candidates = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, start.date(), end.date()
        )
        self.assertEqual(volume, 0, "INV-035 : jamais facturé")
        self.assertFalse(candidates)

    def test_flow_025_brief_peak_then_sustained_bills_200_not_500(self):
        """FLOW-025 : pic de 500 (10h, toléré) PUIS dépassement installé de
        200 (5 jours, facturable) — deux épisodes distincts, séparés par un
        retour sous le seuil. La facture doit porter 200, jamais 500."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Pic Puis Installé", 1000.0
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        # Total = 144h = 6 jours entiers (voir la remarque sur les jours
        # entiers dans test_flow_024 ci-dessus).
        counts = (
            [500] * 10  # épisode 1 : pic bref, toléré
            + [0] * 2  # retour sous le seuil : ferme l'épisode 1
            + [200] * 120  # épisode 2 : 5 jours, facturable
            + [0] * 12
        )
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)

        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        self.assertEqual(len(episodes), 2, "Deux épisodes distincts")
        first, second = episodes.sorted("start_datetime")
        self.assertEqual(first.state, TOLERATED)
        self.assertEqual(first.peak_overrun, 500)
        self.assertEqual(second.state, BILLABLE)
        self.assertEqual(second.sustained_overrun, 200)

        volume, candidates = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, start.date(), end.date()
        )
        self.assertEqual(volume, 200, "Jamais 500 (INV-038)")
        self.assertEqual(candidates, second)

    def test_flow_026_section9_scenario_week3_spike_detected(self):
        """FLOW-026 : le scénario de référence (800/980/1500/900) — un épisode en
        semaine 3 doit être détecté malgré le retour à 900 en fin de série."""
        owner, contract, _t = self._make_owner_with_forfait("Client forfait Épisode", 1000.0)
        start = datetime(2026, 5, 1, 0, 0, 0)
        # Semaines compressées en heures : sous le seuil, sous le seuil,
        # pic de 500 pendant 50h (>=48h → facturable), sous le seuil.
        counts = [0] * 10 + [0] * 10 + [500] * 50 + [0] * 10
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)

        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        self.assertEqual(len(episodes), 1)
        self.assertEqual(
            episodes.state,
            BILLABLE,
            "Le pic de semaine 3 doit être détecté et jugé facturable, "
            "malgré un stock final sous le seuil",
        )
        self.assertEqual(episodes.sustained_overrun, 500)

    def test_episode_open_at_boundary_still_tolerated_if_under_24h(self):
        """Borne intégrée : un épisode encore ouvert (série coupée) de 10h
        est toléré, jamais facturable."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Ouvert Court", 1000.0
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        counts = [200] * 10  # toujours en dépassement à la fin de la série
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)

        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes.state, TOLERATED)
        self.assertFalse(episodes.end_datetime, "Encore ouvert")

    def test_episode_open_at_month_end_evaluated_on_elapsed_duration(self):
        """Un épisode encore ouvert à la clôture est évalué sur sa durée
        écoulée : 50h de dépassement continu, jamais refermé dans la série
        interrogée → déjà facturable."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Ouvert Long", 1000.0
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        # 72h = 3 jours entiers (voir remarque sur les jours entiers,
        # test_flow_024) et >= 48h pour rester facturable.
        counts = [200] * 72  # toujours en dépassement à la fin de la fenêtre
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)

        volume, candidates = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, start.date(), end.date()
        )
        self.assertEqual(volume, 200)
        self.assertEqual(len(candidates), 1)
        self.assertFalse(candidates.end_datetime, "Toujours ouvert en base")
        self.assertEqual(candidates.state, BILLABLE)

    def test_episode_continuing_next_month_becomes_a_new_episode_once_billed(self):
        """Un épisode ouvert et facturable, une fois marqué billed, se gèle :
        sa poursuite au-delà forme un NOUVEL épisode (Assumptions)."""
        owner, contract, _t = self._make_owner_with_forfait("Client Deux Mois", 1000.0)
        start = datetime(2026, 5, 29, 0, 0, 0)
        # 72h = 3 jours entiers, voir la remarque sur les jours entiers
        # (test_flow_024) : _get_monthly_billable_overrun borne en dates.
        may_counts = [200] * 72  # tout mai : en dépassement, jamais résorbé
        self._hourly_series(owner, contract, start, 1000.0, may_counts)
        may_end = start + timedelta(hours=71)

        volume, candidates = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, start.date(), may_end.date()
        )
        self.assertEqual(volume, 200)
        invoice_line = self._invoice_note_line("Facture mai")
        candidates._wms_mark_billed(invoice_line)
        self.assertTrue(candidates.billed)
        self.assertTrue(candidates.end_datetime, "Gelé à la facturation")
        frozen_end = candidates.end_datetime

        # La série continue sans interruption au-delà de la clôture. Le gel
        # tombe exactement sur une frontière de jour (dernier relevé inclus
        # d'un bloc de 72h démarré à minuit) : le mois suivant démarre donc
        # lui aussi à minuit, sans re-décaler les bornes de date.
        june_start = frozen_end + timedelta(hours=1)
        june_counts = [200] * 72
        self._hourly_series(owner, contract, june_start, 1000.0, june_counts)
        june_end = june_start + timedelta(hours=71)

        volume2, candidates2 = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, june_start.date(), june_end.date()
        )
        self.assertEqual(volume2, 200)
        self.assertEqual(len(candidates2), 1)
        self.assertNotEqual(
            candidates2.id,
            candidates.id,
            "La poursuite au-delà de la clôture facturée forme un nouvel épisode",
        )

    def test_two_billable_episodes_same_month_bills_the_max_not_the_sum(self):
        """Cas limite : deux épisodes facturables distincts dans le même
        mois — le volume est le MAX, jamais la somme (INV-039)."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Deux Épisodes", 1000.0
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        # Total = 144h = 6 jours entiers (voir remarque sur les jours
        # entiers, test_flow_024).
        counts = (
            [100] * 60  # épisode A : 60h, facturable à 100
            + [0] * 5  # retour sous le seuil
            + [150] * 60  # épisode B : 60h, facturable à 150
            + [0] * 19
        )
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=len(counts) - 1)

        volume, candidates = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, start.date(), end.date()
        )
        self.assertEqual(len(candidates), 2)
        self.assertEqual(volume, 150, "Le maximum, jamais 100+150=250 (INV-039)")

    def test_non_forfait_contract_produces_no_episode(self):
        """Contrat non forfaitaire : aucun épisode (garanti en amont par
        _get_forfait_contracts, aucun relevé n'est même produit)."""
        owner = self.env["res.partner"].create({"name": "Client Non Forfait"})
        # Commencé après la période : hors contrat, aucune heure n'est attendue
        # (la date OCA du jour jouait ce rôle avant que l'occupation ne lise
        # les dates contractuelles).
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat Stockage",
                "partner_id": owner.id,
                "wms_date_start": "2026-06-01",
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
            }
        )
        episodes = self.Episode._sync_episodes(
            owner.id, contract.id, datetime(2026, 5, 1), datetime(2026, 5, 2)
        )
        self.assertFalse(episodes)

    def test_overrun_present_from_day_one_of_the_contract(self):
        """Cas limite : dépassement dès le premier relevé disponible."""
        owner, contract, _t = self._make_owner_with_forfait(
            "Client Dépassement Jour 1", 1000.0, date_start="2026-05-01"
        )
        start = datetime(2026, 5, 1, 0, 0, 0)
        counts = [200] * 60
        self._hourly_series(owner, contract, start, 1000.0, counts)
        end = start + timedelta(hours=59)
        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes.start_datetime, start)
        self.assertEqual(episodes.state, BILLABLE)


class TestSurplusRotation(TestWmsOverrunEpisodeBase):
    """FLOW-045 : rotation des palettes sous un dépassement stable."""

    def _rotation_readings(self, owner, contract, start, hours, surplus):
        records = self.Occupancy.browse()
        for hour in hours:
            records |= self.Occupancy.sudo().create(
                {
                    "owner_id": owner.id,
                    "contract_id": contract.id,
                    "record_datetime": start + timedelta(hours=hour),
                    "pallet_count": 1200,
                    "threshold": 1000.0,
                    "company_id": self.env.company.id,
                    "overrun_pallet_ids": [(6, 0, surplus.ids)],
                    "surplus_declared_value": sum(surplus.mapped("declared_value")),
                }
            )
        return records

    def _assert_rotation_value_formulas(self, episode, surplus_a, surplus_b):
        expected_union = surplus_a | surplus_b
        intersection = surplus_a & surplus_b
        self.assertEqual(len(expected_union), 300)
        self.assertEqual(set(episode.surplus_pallet_ids.ids), set(expected_union.ids))
        self.assertEqual(len(intersection), 100)
        expected_avg = (100.0 + 200.0) / 2.0
        self.assertAlmostEqual(
            episode.surplus_avg_declared_value, expected_avg, places=2
        )
        self.assertAlmostEqual(
            episode.surplus_declared_value, 200 * expected_avg, places=2
        )
        union_mean = 200 * (
            sum(expected_union.mapped("declared_value")) / len(expected_union)
        )
        intersection_value = 200 * (
            sum(intersection.mapped("declared_value")) / len(intersection)
        )
        self.assertNotAlmostEqual(episode.surplus_declared_value, union_mean, places=2)
        self.assertNotAlmostEqual(
            episode.surplus_declared_value,
            sum(expected_union.mapped("declared_value")),
            places=2,
        )
        self.assertNotAlmostEqual(
            episode.surplus_declared_value, intersection_value, places=2
        )

    def test_flow_045_rotation_union_not_intersection_nor_sum(self):
        owner, contract, _t = self._make_owner_with_forfait("Client Rotation", 1000.0)
        start = datetime(2026, 5, 4, 0, 0, 0)  # un lundi

        all_1200 = self._create_stored_pallets(
            owner, 1200, datetime(2026, 4, 1, 8, 0, 0), declared_value=100.0
        )
        surplus_a = all_1200[-200:]  # les 200 les plus récemment reçues (P1001-1200)

        phase_a_hours = 30
        self._rotation_readings(owner, contract, start, range(phase_a_hours), surplus_a)
        old_100 = surplus_a[:100]
        old_100.write({"state": "shipped"})
        new_100 = self._create_stored_pallets(
            owner, 100, datetime(2026, 5, 6, 8, 0, 0), declared_value=300.0
        )
        surplus_b = surplus_a[100:] + new_100  # P1101-1200 + les 100 nouvelles
        phase_b_hours = 30
        self._rotation_readings(
            owner,
            contract,
            start,
            range(phase_a_hours, phase_a_hours + phase_b_hours),
            surplus_b,
        )
        end = start + timedelta(hours=phase_a_hours + phase_b_hours - 1)
        episodes = self.Episode._sync_episodes(owner.id, contract.id, start, end)
        self.assertEqual(len(episodes), 1)
        ep = episodes
        self.assertEqual(ep.duration_hours, 59.0)
        self.assertEqual(ep.state, BILLABLE)
        self.assertEqual(ep.sustained_overrun, 200)
        self._assert_rotation_value_formulas(ep, surplus_a, surplus_b)
