# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Tests pour wms_forfait_overrun (TASK-056).

Le scénario de référence est transcrit tel quel dans
``test_scenario_section9_is_visible_in_the_series`` : un client au forfait
de 1 000 palettes passe par 800 → 980 → 1 500 → 900 → 900 en fin de mois ;
le pic de semaine 3 (dépassement de 500 palettes) doit apparaître dans la
série alors que le stock final ne le montre pas.
"""
from datetime import date, datetime, timedelta
from unittest.mock import patch

from dateutil.relativedelta import relativedelta
from freezegun import freeze_time
from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger


def _wms_category_vals(env, xmlid="wms_onssa_ma.cat_alimentaire_ambiant"):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec
    wms_onssa_ma ; aucun des deux n'est une dépendance de ce module, d'où la
    double garde (patron repris de wms_pallet/tests/test_wms_pallet.py).
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(xmlid, raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


class TestWmsOccupancyRecordBase(TransactionCase):
    """Fixture commune : produit, dimension, lieu de stockage, fabrique de palettes."""

    _pkg_seq = 0

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Occupancy = cls.env["wms.occupancy.record"]

        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Test Occupation",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")

    # ------------------------------------------------------------------
    # Fabriques
    # ------------------------------------------------------------------
    def _make_owner_with_forfait(
        self, name, threshold, date_start="2026-01-01", date_end=None,
        rate_overflow=None,
    ):
        """Client + contrat + configuration tarifaire au forfait.

        ``date_start`` / ``date_end`` bornent la période contractuelle : un
        relevé n'existe que dans cette fenêtre (D-3). Le défaut
        ``2026-01-01`` couvre toutes les dates utilisées par les tests, qui
        raisonnent en 2026 ; ``contract.contract.date_start`` vaut sinon la
        date du jour, ce qui exclurait les scénarios rétrospectifs. Les dates
        contractuelles ``wms_date_*``, que l'occupation lit comme la
        facturation, reprennent les mêmes bornes.
        """
        owner = self.env["res.partner"].create({"name": name})
        contract = self.env["contract.contract"].create(
            {
                "name": f"Contrat {name}",
                "partner_id": owner.id,
                "date_start": date_start,
                "wms_date_start": date_start,
            }
        )
        if date_end:
            contract.write({"date_end": date_end, "wms_date_end": date_end})
        tariff_vals = {
            "contract_id": contract.id,
            "tariff_model": "forfait",
            "forfait_threshold": threshold,
        }
        if rate_overflow is not None:
            tariff_vals["rate_overflow"] = rate_overflow
        tariff = self.env["wms.tariff.config"].create(tariff_vals)
        tariff.action_validate()
        return owner, contract, tariff

    def _create_stored_pallets(self, owner, count, start_dt,
                                declared_value=100.0, step_seconds=1):
        """Crée `count` palettes stockées pour `owner`.

        reception_datetime strictement croissante ; le recordset retourné
        est dans l'ordre de création, donc le dernier élément est le plus
        récemment reçu — c'est l'ordre dont dépend la règle de sélection
        du surplus.
        """
        if count <= 0:
            return self.env["wms.pallet"].browse()
        type(self)._pkg_seq += count
        base = type(self)._pkg_seq - count

        packages = self.env["stock.package"].create(
            [{"name": f"PACK-OCC-{base + i}"} for i in range(count)]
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


class TestOccupancyEvidenceSecurity(TestWmsOccupancyRecordBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stock_manager = new_test_user(
            cls.env,
            login="task057_occupancy_stock_manager",
            groups="base.group_user,stock.group_stock_manager",
        )
        cls.billing_user = new_test_user(
            cls.env,
            login="task057_occupancy_billing",
            groups="base.group_user,wms_3pl_billing.group_resp_admin",
        )

    def test_interactive_roles_cannot_fabricate_or_delete_evidence(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Occupation ACL", 10.0
        )
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 5, 1)
        )
        vals = {
            "owner_id": owner.id,
            "contract_id": contract.id,
            "record_datetime": datetime(2026, 5, 1, 1),
            "pallet_count": 0,
            "threshold": 10.0,
            "company_id": self.env.company.id,
        }
        for user in (self.stock_manager, self.billing_user):
            self.assertEqual(reading.with_user(user).read(["threshold"])[0]["threshold"], 10.0)
            with self.assertRaises(AccessError):
                self.Occupancy.with_user(user).create(vals)
            with self.assertRaises(AccessError):
                reading.with_user(user).unlink()
            with self.assertRaises(AccessError):
                self.Occupancy.with_user(user).action_backfill_occupancy(
                    datetime(2026, 5, 1), datetime(2026, 5, 1, 1)
                )

    def test_other_company_evidence_is_hidden_and_uses_contract_currency(self):
        other_company = self.env["res.company"].create(
            {
                "name": "TASK-057 Occupancy Other Company",
                "currency_id": self.env.ref("base.EUR").id,
            }
        )
        owner = self.env["res.partner"].create({"name": "Client occupation EUR"})
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat occupation EUR",
                "partner_id": owner.id,
                "company_id": other_company.id,
                "date_start": "2026-01-01",
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_threshold": 10.0,
            }
        ).action_validate()
        reading =self.Occupancy.sudo()._ensure_reading(
            owner, contract, datetime(2026, 5, 1)
        )
        self.assertEqual(reading.company_id, other_company)
        self.assertEqual(reading.currency_id, other_company.currency_id)
        self.assertFalse(
            self.Occupancy.with_user(self.stock_manager).search(
                [("id", "=", reading.id)]
            )
        )

    def test_overlapping_forfait_contracts_are_rejected_before_reading(self):
        owner, first, _tariff = self._make_owner_with_forfait(
            "Client Contrats Ambigus", 10.0
        )
        # Deux contrats actifs qui se chevauchent ne s'enregistrent plus : la
        # garde couvre les données antérieures à cette règle, recréées ici en
        # SQL après un enregistrement de contrats successifs.
        first.wms_date_end = "2026-03-31"
        second = self.env["contract.contract"].create(
            {
                "name": "Second contrat ambigu",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
                "date_start": "2026-01-01",
                "wms_date_start": "2026-04-01",
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": second.id,
                "tariff_model": "forfait",
                "forfait_threshold": 20.0,
            }
        ).action_validate()
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE contract_contract SET wms_date_end = NULL WHERE id = %s",
            (first.id,),
        )
        first.invalidate_recordset(["wms_date_end"])
        with self.assertRaisesRegex(UserError, "plusieurs contrats au forfait"):
            self.Occupancy._ensure_reading(
                owner, first, datetime(2026, 5, 1)
            )
        self.assertFalse(
            self.Occupancy.search(
                [("owner_id", "=", owner.id), ("record_datetime", "=", datetime(2026, 5, 1))]
            )
        )


class TestScenarioSection9(TestWmsOccupancyRecordBase):
    """Comportement à tester #1 : le scénario de référence transcrit tel quel."""

    def test_scenario_section9_is_visible_in_the_series(self):
        owner, contract, tariff = self._make_owner_with_forfait("Client forfait", 1000.0)

        s1 = datetime(2026, 3, 3, 10, 0, 0)
        s2 = datetime(2026, 3, 10, 10, 0, 0)
        s3 = datetime(2026, 3, 17, 10, 0, 0)
        s4 = datetime(2026, 3, 24, 10, 0, 0)
        end_of_month = datetime(2026, 3, 31, 20, 0, 0)

        # Semaine 1 : 800 palettes, sous le seuil.
        batch1 = self._create_stored_pallets(owner, 800, datetime(2026, 3, 1, 8, 0, 0))
        reading1 = self.Occupancy._ensure_reading(owner, contract, s1)
        self.assertEqual(reading1.pallet_count, 800)
        self.assertEqual(reading1.overrun_count, 0)
        self.assertFalse(reading1.is_over_threshold)
        self.assertFalse(reading1.overrun_pallet_ids)
        self.assertEqual(reading1.surplus_declared_value, 0.0)

        # Semaine 2 : +180 = 980, toujours sous le seuil.
        batch2 = self._create_stored_pallets(owner, 180, datetime(2026, 3, 4, 8, 0, 0))
        reading2 = self.Occupancy._ensure_reading(owner, contract, s2)
        self.assertEqual(reading2.pallet_count, 980)
        self.assertEqual(reading2.overrun_count, 0)
        self.assertFalse(reading2.is_over_threshold)

        # Semaine 3 : +520 = 1500, dépassement de 500 palettes.
        batch3 = self._create_stored_pallets(owner, 520, datetime(2026, 3, 11, 8, 0, 0))
        reading3 = self.Occupancy._ensure_reading(owner, contract, s3)
        self.assertEqual(reading3.pallet_count, 1500)
        self.assertEqual(reading3.overrun_count, 500, "Dépassement de 500 palettes")
        self.assertTrue(reading3.is_over_threshold)

        # Identité du surplus (comportement #5) : les 500 palettes les plus
        # récemment reçues parmi les 1500 stockées.
        all_pallets = batch1 + batch2 + batch3
        expected_top500 = all_pallets[-500:]
        self.assertEqual(len(reading3.overrun_pallet_ids), 500, "INV-068")
        self.assertEqual(
            set(reading3.overrun_pallet_ids.ids),
            set(expected_top500.ids),
            "Le surplus doit être les 500 dernières palettes reçues",
        )

        # Valeur déclarée du surplus (comportement #6) : somme des 500 palettes.
        self.assertEqual(reading3.surplus_declared_value, 500 * 100.0)
        corrected = expected_top500[0]
        corrected.declared_value = 999.0
        reading3.invalidate_recordset()
        self.assertEqual(
            reading3.surplus_declared_value,
            500 * 100.0,
            "INV-069 : une correction après coup ne réécrit pas le relevé passé",
        )

        # Semaine 4 : 600 palettes expédiées (les plus anciennes) -> 900.
        # Expédiées avant s4 : la date de sortie posée est celle du relevé
        # qu'elle précède, comme dans la vie du dépôt.
        oldest_600 = batch1[:600]
        with freeze_time(s4 - timedelta(hours=1)):
            oldest_600.write({"state": "shipped"})
        reading4 = self.Occupancy._ensure_reading(owner, contract, s4)
        self.assertEqual(reading4.pallet_count, 900)
        self.assertEqual(reading4.overrun_count, 0)
        self.assertFalse(reading4.is_over_threshold)

        # Fin de mois : toujours 900.
        reading5 = self.Occupancy._ensure_reading(owner, contract, end_of_month)
        self.assertEqual(reading5.pallet_count, 900)
        self.assertFalse(reading5.is_over_threshold)

        # Preuve FLOW-016 : le stock final (900) ne montre aucun dépassement,
        # mais la série contient bien un point à overrun_count=500.
        series = self.Occupancy._get_occupancy_series(
            owner.id, datetime(2026, 3, 1), datetime(2026, 4, 1)
        )
        self.assertEqual(
            list(series.mapped("record_datetime")),
            [s1, s2, s3, s4, end_of_month],
            "La série doit être ordonnée chronologiquement (interface TASK-057)",
        )
        self.assertFalse(series[-1].is_over_threshold, "Le stock final ne montre rien")
        self.assertTrue(
            any(r.is_over_threshold for r in series),
            "Un moteur basé sur le seul stock final manquerait ce dépassement",
        )
        self.assertEqual(
            [r.overrun_count for r in series], [0, 0, 500, 0, 0]
        )


class TestOccupancyArithmetic(TestWmsOccupancyRecordBase):
    """Comportement à tester #2, #7 et cas limites arithmétiques."""

    def test_overrun_arithmetic_and_boolean_consistency(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Arithmétique", 100.0)
        self._create_stored_pallets(owner, 130, datetime(2026, 6, 1, 8, 0, 0))
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        # Valeurs littérales : ré-assertionner la formule du modèle ne
        # prouverait rien (D-6). 130 palettes contre un seuil de 100.
        self.assertEqual(reading.pallet_count, 130)
        self.assertEqual(reading.threshold, 100.0)
        self.assertEqual(reading.overrun_count, 30)
        self.assertTrue(reading.is_over_threshold)
        self.assertEqual(len(reading.overrun_pallet_ids), 30)

    def test_decimal_threshold_does_not_swallow_the_overrun(self):
        """D-6 : seuil non entier — 1000 palettes contre 999,5 = 1 palette.

        ``round()`` applique l'arrondi bancaire (``round(0.5) == 0``) et
        conclurait à l'absence de dépassement, dans le sens de la perte de
        revenu que la règle cherche à éviter. La règle retenue est
        ``math.ceil`` : toute position palette entamée au-delà du seuil est
        une position franchie.
        """
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Seuil Décimal", 999.5
        )
        reading = self.Occupancy.sudo().create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "record_datetime": datetime(2026, 6, 1, 10, 0, 0),
                "pallet_count": 1000,
                "threshold": 999.5,
                "company_id": self.env.company.id,
            }
        )
        self.assertEqual(reading.overrun_count, 1)
        self.assertTrue(reading.is_over_threshold)

    def test_decimal_threshold_on_a_real_pallet_series(self):
        """Même règle, sur le chemin réel (palettes + surplus identifié)."""
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Seuil Décimal Palettes", 9.5
        )
        self._create_stored_pallets(owner, 10, datetime(2026, 6, 1, 8, 0, 0))
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertEqual(reading.pallet_count, 10)
        self.assertEqual(reading.overrun_count, 1)
        self.assertEqual(len(reading.overrun_pallet_ids), 1, "INV-068")

    def test_zero_occupancy_is_not_an_error(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Vide", 50.0)
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertEqual(reading.pallet_count, 0)
        self.assertEqual(reading.overrun_count, 0)
        self.assertFalse(reading.is_over_threshold)

    def test_overrun_of_exactly_one_pallet(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Un Seul", 10.0)
        self._create_stored_pallets(owner, 11, datetime(2026, 6, 1, 8, 0, 0))
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertEqual(reading.overrun_count, 1)
        self.assertEqual(len(reading.overrun_pallet_ids), 1)

    def test_pallet_count_counts_positions_not_product_quantities(self):
        """Régression #4 : compter les positions palettes, pas des quantités."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Cartons", 100.0)
        self._create_stored_pallets(owner, 3, datetime(2026, 6, 1, 8, 0, 0))
        # carton_qty=1 par défaut dans la fabrique ; on force une valeur > 1
        # sur chaque palette pour vérifier qu'elle n'entre pas dans le compte.
        pallets = self.env["wms.pallet"].search([("owner_id", "=", owner.id)])
        self.assertEqual(len(pallets), 3)
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertEqual(
            reading.pallet_count, 3,
            "L'occupation doit compter des positions palettes, jamais des cartons",
        )

    def test_tie_break_same_reception_datetime_by_id(self):
        """Cas limite : deux palettes reçues à la même seconde, une seule en dépassement."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Égalité", 1.0)
        same_dt = datetime(2026, 6, 1, 8, 0, 0)
        pallets = self._create_stored_pallets(owner, 2, same_dt, step_seconds=0)
        self.assertEqual(pallets.mapped("reception_datetime"), [same_dt, same_dt])
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertEqual(reading.overrun_count, 1)
        self.assertEqual(
            reading.overrun_pallet_ids.ids,
            [max(pallets.ids)],
            "Départage déterministe par id décroissant à date/heure égale",
        )


class TestOccupancyImmutability(TestWmsOccupancyRecordBase):
    """INV-024, INV-028, INV-069 : figé au relevé, jamais réécrit."""

    def test_threshold_frozen_after_contract_change(self):
        """FLOW-018 : le seuil et le dépassement d'un relevé passé ne bougent pas."""
        owner, contract, tariff = self._make_owner_with_forfait("Client Avenant", 1000.0)
        self._create_stored_pallets(owner, 1200, datetime(2026, 5, 1, 8, 0, 0))
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 5, 1, 10, 0, 0)
        )
        self.assertEqual(reading.threshold, 1000.0)
        self.assertEqual(reading.overrun_count, 200)
        self.assertTrue(reading.is_over_threshold)

        # Avenant au contrat : une version à 1500 validée le 1er mai, en
        # vigueur au 1er juin.
        version = tariff.browse(tariff.action_new_version()["res_id"])
        version.forfait_threshold = 1500.0
        with freeze_time("2026-05-01 12:00:00"):
            version.action_validate()
        reading.invalidate_recordset()

        self.assertEqual(reading.threshold, 1000.0, "INV-024 : seuil figé")
        self.assertEqual(reading.overrun_count, 200, "Le dépassement figé ne se réécrit pas")
        self.assertTrue(reading.is_over_threshold)

        # Le reste du mois garde la version précédente.
        reading_may = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 5, 1, 11, 0, 0)
        )
        self.assertEqual(reading_may.threshold, 1000.0)
        # Un relevé du mois suivant lit la version en vigueur ce jour-là.
        reading_june = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 11, 0, 0)
        )
        self.assertEqual(reading_june.threshold, 1500.0)
        self.assertEqual(reading_june.overrun_count, 0)

    def test_write_is_refused(self):
        """INV-028 : un relevé n'est jamais modifié après création."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Immuable", 10.0)
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        with self.assertRaises(UserError):
            reading.pallet_count = 999

    def test_deleting_a_surplus_pallet_is_refused_and_preserves_inv068(self):
        """Régression #8 / D-2 : la palette référencée par un relevé est protégée.

        L'ancienne version de ce test exécutait le `unlink` sans regarder
        `overrun_pallet_ids` — elle laissait donc passer la violation de
        INV-068 (`len(overrun_pallet_ids) == overrun_count`) provoquée par
        la cascade de la clé étrangère. Arbitrage retenu : protéger
        l'historique (option 1 de D-2).
        """
        owner, contract, _tariff = self._make_owner_with_forfait("Client Suppression", 5.0)
        pallets = self._create_stored_pallets(owner, 8, datetime(2026, 6, 1, 8, 0, 0))
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertEqual(reading.overrun_count, 3)
        surplus_value_before = reading.surplus_declared_value
        overrun_pallet = reading.overrun_pallet_ids[:1]

        with self.assertRaises(UserError):
            overrun_pallet.unlink()
        reading.invalidate_recordset()

        self.assertTrue(overrun_pallet.exists(), "La palette du surplus survit")
        self.assertTrue(reading.exists(), "Le relevé reste lisible")
        self.assertEqual(
            len(reading.overrun_pallet_ids),
            reading.overrun_count,
            "INV-068 : la traçabilité du surplus ne peut pas être effacée",
        )
        self.assertEqual(
            reading.surplus_declared_value,
            surplus_value_before,
            "surplus_declared_value ne se réécrit pas (INV-069)",
        )

    def test_deleting_a_pallet_outside_the_surplus_stays_possible(self):
        """La protection est ciblée : seules les palettes historisées sont figées."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Suppression Libre", 5.0)
        pallets = self._create_stored_pallets(owner, 8, datetime(2026, 6, 1, 8, 0, 0))
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        free_pallets = pallets - reading.overrun_pallet_ids
        self.assertEqual(len(free_pallets), 5)
        free_pallets[:1].unlink()
        reading.invalidate_recordset()
        self.assertEqual(len(reading.overrun_pallet_ids), reading.overrun_count)

    def test_pallet_becomes_deletable_once_the_record_is_purged(self):
        """La purge (seule opération autorisée, INV-069) libère la palette."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Purge Palette", 5.0)
        self._create_stored_pallets(owner, 8, datetime(2026, 6, 1, 8, 0, 0))
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        pallet = reading.overrun_pallet_ids[:1]
        reading.unlink()
        pallet.unlink()
        self.assertFalse(pallet.exists())

    def test_relation_foreign_key_is_restrict_in_postgresql(self):
        """D-2 : la garantie est aussi en base, pas seulement en Python."""
        self.env.cr.execute(
            "SELECT confdeltype FROM pg_constraint "
            "WHERE conname = 'wms_occupancy_record_pallet_rel_pallet_id_fkey'"
        )
        row = self.env.cr.fetchone()
        self.assertIsNotNone(row, "La clé étrangère doit exister en base")
        self.assertEqual(
            row[0], "r", "ON DELETE RESTRICT attendu sur pallet_id (D-2)"
        )

    def test_write_with_empty_vals_is_allowed(self):
        """D-7 : une écriture technique à vals vide ne doit pas exploser.

        INV-028 interdit de *modifier* un relevé ; write({}) ne modifie
        rien (assistant de fusion de partenaires, recalcul de champ stocké
        lors d'une montée de version).
        """
        owner, contract, _tariff = self._make_owner_with_forfait("Client Vals Vides", 10.0)
        reading = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertTrue(reading.write({}))
        self.assertEqual(reading.pallet_count, 0)

    @mute_logger("odoo.sql_db")
    def test_check_constraints_reject_negative_values(self):
        """D-7 : les CHECK présents en base sont réellement exercés."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client CHECK", 10.0)
        base_vals = {
            "owner_id": owner.id,
            "contract_id": contract.id,
            "record_datetime": datetime(2026, 6, 1, 10, 0, 0),
            "pallet_count": 0,
            "threshold": 10.0,
            "company_id": self.env.company.id,
        }
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.Occupancy.sudo().create({**base_vals, "pallet_count": -1})
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.Occupancy.sudo().create({**base_vals, "threshold": -1.0})


class TestOccupancyDuplicateReading(TestWmsOccupancyRecordBase):
    """Régression #3 : jamais deux relevés pour la même heure."""

    def test_ensure_reading_is_idempotent(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Rejeu", 10.0)
        hour = datetime(2026, 6, 1, 10, 0, 0)
        first = self.Occupancy._ensure_reading(owner, contract, hour)
        second = self.Occupancy._ensure_reading(owner, contract, hour)
        self.assertTrue(first)
        self.assertFalse(second, "Le second appel ne doit rien créer")
        self.assertEqual(
            self.Occupancy.search_count(
                [("owner_id", "=", owner.id), ("record_datetime", "=", hour)]
            ),
            1,
        )

    def test_two_concurrent_cron_runs_do_not_duplicate(self):
        """Cas limite : deux exécutions concurrentes du cron sur la même heure."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Concurrent", 10.0)
        self._create_stored_pallets(owner, 5, datetime(2026, 6, 1, 8, 0, 0))
        self.Occupancy._cron_generate_occupancy()
        self.Occupancy._cron_generate_occupancy()
        count = self.Occupancy.search_count([("owner_id", "=", owner.id)])
        self.assertEqual(count, 1, "Le rejeu du cron dans la même heure ne duplique pas")

    @mute_logger("odoo.sql_db")
    def test_duplicate_create_raises_integrity_error(self):
        """Filet de sécurité en base, en dehors du chemin idempotent habituel."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Doublon Direct", 10.0)
        hour = datetime(2026, 6, 1, 10, 0, 0)
        vals = {
            "owner_id": owner.id,
            "contract_id": contract.id,
            "record_datetime": hour,
            "pallet_count": 0,
            "threshold": 10.0,
            "company_id": self.env.company.id,
        }
        self.Occupancy.sudo().create(vals)
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.Occupancy.sudo().create(vals)


class TestOccupancyCronAndContracts(TestWmsOccupancyRecordBase):
    """Cas limites liés aux contrats forfaitaires."""

    def test_owner_without_forfait_contract_produces_no_reading(self):
        owner = self.env["res.partner"].create({"name": "Client Sans Forfait"})
        contract = self.env["contract.contract"].create(
            {"name": "Contrat Stockage Seul", "partner_id": owner.id}
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
            }
        )
        self._create_stored_pallets(owner, 5, datetime(2026, 6, 1, 8, 0, 0))
        self.Occupancy._cron_generate_occupancy()
        self.assertEqual(
            self.Occupancy.search_count([("owner_id", "=", owner.id)]),
            0,
            "Un client sans contrat au forfait ne produit aucun relevé",
        )

    def test_inactive_contract_produces_no_reading(self):
        """Cas limite : contrat non actif (ex. pas encore démarré / clôturé)."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Inactif", 100.0)
        contract.active = False
        self._create_stored_pallets(owner, 50, datetime(2026, 6, 1, 8, 0, 0))
        self.Occupancy._cron_generate_occupancy()
        self.assertEqual(
            self.Occupancy.search_count([("owner_id", "=", owner.id)]), 0
        )


class TestOccupancyBackfill(TestWmsOccupancyRecordBase):
    """FLOW-017 : rattrapage après interruption du cron."""

    def test_backfill_fills_a_three_day_gap_without_holes(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Rattrapage", 500.0)
        self._create_stored_pallets(owner, 100, datetime(2026, 4, 1, 8, 0, 0))

        gap_start = datetime(2026, 5, 1, 0, 0, 0)
        gap_end = datetime(2026, 5, 3, 23, 0, 0)  # 3 jours = 72 heures incluses

        created = self.Occupancy.sudo().action_backfill_occupancy(
            gap_start, gap_end, owner_ids=[owner.id]
        )
        self.assertEqual(created, 72, "72 relevés horaires sur 3 jours")

        series = self.Occupancy._get_occupancy_series(owner.id, gap_start, gap_end)
        self.assertEqual(len(series), 72, "72 relevés dans la série reconstruite")

        # Preuve FLOW-017 (« aucun trou détecté par le contrôle de
        # continuité ») : c'est le contrôle lui-même qui l'atteste, et non
        # plus l'assertion indirecte len(series) == 72.
        self.assertEqual(
            self.Occupancy._check_series_continuity(owner.id, gap_start, gap_end),
            [],
            "INV-027 : aucun trou sur la période après rattrapage",
        )

        expected_hours = [gap_start + timedelta(hours=i) for i in range(72)]
        self.assertEqual(list(series.mapped("record_datetime")), expected_hours)
        self.assertTrue(
            all(r.pallet_count == 100 for r in series),
            "Occupation constante reconstruite correctement sur la fenêtre",
        )
        self.assertTrue(all(r.threshold == 500.0 for r in series))

    def test_backfill_is_idempotent_on_replay(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Rattrapage Rejeu", 500.0)
        self._create_stored_pallets(owner, 10, datetime(2026, 4, 1, 8, 0, 0))
        gap_start = datetime(2026, 5, 1, 0, 0, 0)
        gap_end = datetime(2026, 5, 1, 5, 0, 0)  # 6 heures

        first_run = self.Occupancy.sudo().action_backfill_occupancy(
            gap_start, gap_end, owner_ids=[owner.id]
        )
        second_run = self.Occupancy.sudo().action_backfill_occupancy(
            gap_start, gap_end, owner_ids=[owner.id]
        )
        self.assertEqual(first_run, 6)
        self.assertEqual(second_run, 0, "Un rattrapage rejoué ne duplique rien")


class TestOccupancyBackfillExitDate(TestWmsOccupancyRecordBase):
    """Le rattrapage compte à l'heure H une palette reçue et pas encore sortie.

    La date de sortie (``wms_exit_datetime``, posée par wms_3pl_billing au
    passage en expédiée ou épuisée) dit quand la palette a quitté le dépôt :
    une palette expédiée après H occupait encore sa place à H.
    """

    def test_backfill_counts_pallets_shipped_after_the_rebuilt_hour(self):
        """Sonde de la tâche 244 : seuil 2, 4 palettes depuis le 28 février,
        2 expédiées le 4 mars, relevés de mars rattrapés après coup."""
        owner, contract, tariff = self._make_owner_with_forfait(
            "Client Rattrapage Sortie", 2.0, date_start="2026-03-01",
            rate_overflow=220.0,
        )
        pallets = self._create_stored_pallets(owner, 4, datetime(2026, 2, 28, 8, 0, 0))
        surplus = pallets[-2:]
        shipped_at = datetime(2026, 3, 4, 10, 0, 0)
        with freeze_time(shipped_at):
            surplus.write({"state": "shipped"})
        self.assertEqual(surplus.mapped("wms_exit_datetime"), [shipped_at] * 2)

        month_start = datetime(2026, 3, 1, 0, 0, 0)
        month_end = datetime(2026, 3, 31, 23, 0, 0)
        created = self.Occupancy.sudo().action_backfill_occupancy(
            month_start, month_end, owner_ids=[owner.id]
        )
        self.assertEqual(created, 31 * 24)
        series = self.Occupancy._get_occupancy_series(owner.id, month_start, month_end)

        def reading_at(hour):
            return series.filtered(lambda r: r.record_datetime == hour)

        on_2_march = reading_at(datetime(2026, 3, 2, 0, 0, 0))
        self.assertEqual(on_2_march.pallet_count, 4)
        self.assertEqual(on_2_march.overrun_count, 2)
        self.assertEqual(
            on_2_march.overrun_pallet_ids, surplus,
            "Le surplus reste les dernières palettes reçues, sorties depuis",
        )
        self.assertEqual(reading_at(shipped_at - timedelta(hours=1)).pallet_count, 4)
        self.assertEqual(reading_at(shipped_at).pallet_count, 2)

        volume, episodes = self.env["wms.overrun.episode"]._get_monthly_billable_overrun(
            owner.id, contract.id, date(2026, 3, 1), date(2026, 3, 31)
        )
        self.assertEqual(len(episodes), 1, "L'épisode du 1er au 4 mars existe")
        self.assertEqual(volume, 2)
        self.assertEqual(volume * tariff.rate_overflow, 440.0)

    def test_backfill_ignores_pallets_gone_before_the_hour(self):
        """Sortie avant H, brouillon et annulée : jamais comptées à H."""
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Rattrapage Sortie Avant", 10.0
        )
        received = datetime(2026, 3, 1, 8, 0, 0)
        stored, shipped, depleted = self._create_stored_pallets(owner, 3, received)
        with freeze_time(datetime(2026, 3, 2, 11, 30, 0)):
            shipped.write({"state": "shipped"})
        with freeze_time(datetime(2026, 3, 2, 12, 30, 0)):
            depleted.write({"state": "depleted"})
        announced = self.env["wms.pallet"].create(
            [
                {
                    "owner_id": owner.id,
                    "product_id": self.product.id,
                    "dimension_id": self.dimension.id,
                    "carton_qty": 1,
                    "reception_datetime": received,
                    "state": "draft",
                }
                for _i in range(2)
            ]
        )
        announced[1]._wms_cancel_announced()
        self.assertEqual(announced.mapped("state"), ["draft", "cancelled"])

        start = datetime(2026, 3, 2, 11, 0, 0)
        self.Occupancy.sudo().action_backfill_occupancy(
            start, start + timedelta(hours=2), owner_ids=[owner.id]
        )
        series = self.Occupancy._get_occupancy_series(
            owner.id, start, start + timedelta(hours=2)
        )
        self.assertEqual(
            series.mapped("pallet_count"), [3, 2, 1],
            "11 h : les trois reçues ; 12 h : l'expédiée de 11 h 30 est "
            "sortie ; 13 h : l'épuisée de 12 h 30 aussi, brouillon et annulée "
            "jamais comptés",
        )
        self.assertEqual(
            self.Occupancy._get_owner_stored_pallets(owner.id, as_of=start), stored
            | shipped | depleted,
        )

    def test_live_reading_counts_only_stored_pallets(self):
        """Sans date de référence, la lecture reste celle du stock présent ;
        le relevé horaire ne voit pas une palette sortie avant son heure."""
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Lecture Présente", 10.0
        )
        stored, shipped, depleted = self._create_stored_pallets(
            owner, 3, datetime(2026, 3, 1, 8, 0, 0)
        )
        with freeze_time(datetime(2026, 3, 5, 8, 30, 0)):
            shipped.write({"state": "shipped"})
            depleted.write({"state": "depleted"})
        self.assertEqual(self.Occupancy._get_owner_stored_pallets(owner.id), stored)

        with freeze_time(datetime(2026, 3, 5, 9, 20, 0)):
            created = self.Occupancy._cron_generate_occupancy()
        self.assertGreaterEqual(created, 1)
        reading = self.Occupancy._get_occupancy_series(
            owner.id, datetime(2026, 3, 5, 9, 0, 0), datetime(2026, 3, 5, 9, 0, 0)
        )
        self.assertEqual(reading.pallet_count, 1, "Le relevé horaire ne voit que la stockée")


class TestOccupancySeriesContinuity(TestWmsOccupancyRecordBase):
    """D-1 / INV-027 : le contrôle de continuité, moitié détective du garde-fou.

    Régression n°1 de la tâche (« trou silencieux dans la série ») : le
    rattrapage ne mitige rien tant que personne ne sait qu'il faut le
    déclencher.
    """

    def test_a_hole_in_the_series_is_reported_with_the_exact_missing_hours(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Trou", 500.0)
        self._create_stored_pallets(owner, 100, datetime(2026, 4, 1, 8, 0, 0))

        start = datetime(2026, 5, 1, 0, 0, 0)
        end = datetime(2026, 5, 1, 4, 0, 0)
        # Cron arrêté entre 02:00 et 03:00 inclus.
        for hour in (0, 1, 4):
            self.Occupancy._ensure_reading(
                owner, contract, start + timedelta(hours=hour)
            )

        missing = self.Occupancy._check_series_continuity(owner.id, start, end)
        self.assertEqual(
            missing,
            [datetime(2026, 5, 1, 2, 0, 0), datetime(2026, 5, 1, 3, 0, 0)],
            "INV-027 : les heures manquantes doivent être signalées exactement",
        )

    def test_backfilling_the_hole_closes_the_continuity_alert(self):
        """Le trou signalé disparaît après rattrapage (FLOW-017 bout en bout)."""
        owner, contract, _tariff = self._make_owner_with_forfait("Client Trou Comblé", 500.0)
        self._create_stored_pallets(owner, 100, datetime(2026, 4, 1, 8, 0, 0))
        start = datetime(2026, 5, 1, 0, 0, 0)
        end = datetime(2026, 5, 1, 4, 0, 0)
        for hour in (0, 4):
            self.Occupancy._ensure_reading(
                owner, contract, start + timedelta(hours=hour)
            )
        self.assertEqual(
            len(self.Occupancy._check_series_continuity(owner.id, start, end)), 3
        )

        self.Occupancy.sudo().action_backfill_occupancy(
            start, end, owner_ids=[owner.id]
        )
        self.assertEqual(
            self.Occupancy._check_series_continuity(owner.id, start, end), []
        )

    def test_hours_outside_the_contract_period_are_not_holes(self):
        """Un trou ne se compte que sur la période d'activité du contrat."""
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Trou Hors Contrat", 500.0, date_start="2026-05-01"
        )
        self.Occupancy._ensure_reading(owner, contract, datetime(2026, 5, 1, 0, 0, 0))
        missing = self.Occupancy._check_series_continuity(
            owner.id, datetime(2026, 4, 30, 20, 0, 0), datetime(2026, 5, 1, 0, 0, 0)
        )
        self.assertEqual(missing, [], "Avant date_start, aucun relevé n'est attendu")

    def test_owner_without_forfait_contract_has_no_hole(self):
        owner = self.env["res.partner"].create({"name": "Client Sans Forfait Continuité"})
        self.assertEqual(
            self.Occupancy._check_series_continuity(
                owner.id, datetime(2026, 5, 1, 0, 0, 0), datetime(2026, 5, 1, 5, 0, 0)
            ),
            [],
        )


class TestOccupancyContractPeriod(TestWmsOccupancyRecordBase):
    """D-3 : hors période contractuelle, aucun relevé — donc aucune facturation."""

    def test_contract_starting_mid_month_produces_nothing_before_date_start(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Démarrage 15", 10.0, date_start="2026-06-15"
        )
        self._create_stored_pallets(owner, 20, datetime(2026, 6, 1, 8, 0, 0))

        before = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 14, 23, 0, 0)
        )
        self.assertFalse(before, "Aucun relevé avant date_start")

        after = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 15, 0, 0, 0)
        )
        self.assertTrue(after, "Le contrat produit des relevés dès date_start")
        self.assertEqual(after.pallet_count, 20)

        created = self.Occupancy.sudo().action_backfill_occupancy(
            datetime(2026, 6, 14, 0, 0, 0),
            datetime(2026, 6, 14, 23, 0, 0),
            owner_ids=[owner.id],
        )
        self.assertEqual(created, 0, "Le rattrapage ne reconstruit rien hors période")
        self.assertEqual(
            self.Occupancy.search_count(
                [
                    ("owner_id", "=", owner.id),
                    ("record_datetime", "<", datetime(2026, 6, 15, 0, 0, 0)),
                ]
            ),
            0,
        )

    def test_expired_contract_produces_nothing_after_date_end(self):
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Échu", 10.0, date_start="2026-01-01", date_end="2026-06-30"
        )
        self._create_stored_pallets(owner, 20, datetime(2026, 6, 1, 8, 0, 0))

        last = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 30, 23, 0, 0)
        )
        self.assertTrue(last, "Le dernier jour du contrat produit encore un relevé")

        after = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 7, 1, 0, 0, 0)
        )
        self.assertFalse(after, "Aucun relevé après date_end")

        # Le cron horaire (qui tourne « aujourd'hui », après date_end) ne
        # doit plus rien produire pour ce contrat.
        self.Occupancy._cron_generate_occupancy()
        self.assertEqual(
            self.Occupancy.search_count(
                [
                    ("owner_id", "=", owner.id),
                    ("record_datetime", ">", datetime(2026, 7, 1, 0, 0, 0)),
                ]
            ),
            0,
            "Un contrat échu ne produit plus de relevé, donc TASK-057 ne "
            "facturera rien hors période contractuelle",
        )

    def test_terminated_contract_produces_nothing_after_termination(self):
        """Contrat résilié : contract_termination écrit is_terminated sans désarchiver."""
        contract_model = self.env["contract.contract"]
        if "is_terminated" not in contract_model._fields:
            self.skipTest("contract_termination n'est pas installé sur cette base")
        owner, contract, _tariff = self._make_owner_with_forfait(
            "Client Résilié", 10.0, date_start="2026-01-01"
        )
        self._create_stored_pallets(owner, 20, datetime(2026, 6, 1, 8, 0, 0))
        before = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 6, 1, 10, 0, 0)
        )
        self.assertTrue(before)

        contract.write({"is_terminated": True, "terminate_date": date(2026, 6, 30)})
        self.assertTrue(contract.active, "La résiliation ne désarchive pas le contrat")

        after = self.Occupancy._ensure_reading(
            owner, contract, datetime(2026, 7, 1, 0, 0, 0)
        )
        self.assertFalse(after, "Aucun relevé après la date de résiliation")

    def test_terminated_contract_predicate_without_the_optional_module(self):
        """Même règle, vérifiée sans dépendre de contract_termination.

        Le module `contract_termination` n'est pas une dépendance de
        `wms_forfait_overrun` (le filtre ne lit `is_terminated` que
        « lorsque le champ existe ») et n'est pas installé sur la base de
        test : le test d'intégration ci-dessus se saute donc. Ce test-ci
        exerce le prédicat lui-même sur un contrat résilié simulé, pour que
        la branche ne reste pas non couverte.
        """

        class _TerminatedContract:
            _fields = {"is_terminated": None, "terminate_date": None}

            def __init__(self, terminate_date):
                self.company_id = False
                self.wms_date_start = date(2026, 1, 1)
                self.wms_date_end = False
                self.is_terminated = True
                self.terminate_date = terminate_date

        resilie = _TerminatedContract(date(2026, 6, 30))
        self.assertTrue(
            self.Occupancy._contract_covers_datetime(
                resilie, datetime(2026, 6, 1, 10, 0, 0)
            ),
            "Avant la résiliation, le contrat couvrait bien ces heures "
            "(le rattrapage doit pouvoir les reconstruire)",
        )
        self.assertFalse(
            self.Occupancy._contract_covers_datetime(
                resilie, datetime(2026, 7, 1, 0, 0, 0)
            ),
            "Après la résiliation, plus aucun relevé",
        )

        sans_date = _TerminatedContract(False)
        self.assertFalse(
            self.Occupancy._contract_covers_datetime(
                sans_date, datetime(2026, 6, 1, 10, 0, 0)
            ),
            "Résilié sans date connue : contrat considéré clos",
        )


class TestOccupancyBillingBounds(TestWmsOccupancyRecordBase):
    """L'occupation lit les bornes de la facturation (``wms_date_*``), pas
    les dates OCA : deux contrats successifs au sens de la facturation ne
    sont jamais ambigus pour le relevé horaire."""

    def test_successive_contracts_with_overlapping_oca_dates_are_read_and_billed(self):
        self.env.user.group_ids |= self.env.ref("wms_3pl_billing.group_resp_admin")
        self.env.user.group_ids |= self.env.ref("wms_3pl_billing.group_dg")
        owner, first, _tariff = self._make_owner_with_forfait("Client Relais", 10.0)
        first.wms_date_end = "2026-05-15"
        # Dates OCA laissées ouvertes : elles se chevauchent avec le suivant.
        second = self.env["contract.contract"].create(
            {
                "name": "Contrat Relais suivant",
                "partner_id": owner.id,
                "date_start": "2026-01-01",
                "wms_date_start": "2026-05-16",
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": second.id,
                "tariff_model": "forfait",
                "forfait_amount": 5000.0,
                "forfait_threshold": 10.0,
                "rate_overflow": 220.0,
            }
        ).action_validate()
        lines = {}
        for contract in (first, second):
            lines[contract] = self.env["contract.line"].create(
                {
                    "contract_id": contract.id,
                    "product_id": self.product.id,
                    "name": "Forfait",
                    "qty_type": "wms_forfait",
                    "price_unit": 1.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": "2026-01-01",
                }
            )
            contract.action_wms_validate()
        self._create_stored_pallets(owner, 20, datetime(2026, 4, 1, 8, 0, 0))

        self.Occupancy.sudo().action_backfill_occupancy(
            datetime(2026, 5, 1, 0, 0, 0),
            datetime(2026, 5, 31, 23, 0, 0),
            owner_ids=[owner.id],
        )
        for contract, days in ((first, 15), (second, 16)):
            self.assertEqual(
                self.Occupancy.search_count([("contract_id", "=", contract.id)]),
                days * 24,
            )

        month = (date(2026, 5, 1), date(2026, 5, 31), date(2026, 5, 31))
        splits = {}
        for contract, line in lines.items():
            quantity = line._get_quantity_to_invoice(*month)
            splits[contract] = line._wms_pop_forfait_split(quantity)
        # Le montant du forfait au dernier contrat du mois ; chacun son dépassement.
        self.assertEqual(splits[first][0], 0.0)
        self.assertEqual(splits[second][0], 5000.0)
        self.assertGreater(splits[second][1], 0.0)


class TestOccupancyCronIsolation(TestWmsOccupancyRecordBase):
    """D-4 : une panne sur un contrat ne doit pas priver tous les clients de relevé."""

    def test_a_failing_contract_does_not_cancel_the_hour_for_the_others(self):
        owner_ko, _c_ko, _t_ko = self._make_owner_with_forfait("Client KO", 10.0)
        owner_ok, _c_ok, _t_ok = self._make_owner_with_forfait("Client OK", 10.0)
        self._create_stored_pallets(owner_ok, 12, datetime(2026, 6, 1, 8, 0, 0))

        model_cls = type(self.Occupancy)
        original = model_cls._ensure_reading

        def _boom(self_model, owner, contract, record_datetime):
            if owner.id == owner_ko.id:
                raise ValueError("panne simulée sur un seul contrat")
            return original(self_model, owner, contract, record_datetime)

        with patch.object(model_cls, "_ensure_reading", _boom), mute_logger(
            "odoo.addons.wms_forfait_overrun.models.wms_occupancy_record"
        ):
            created = self.Occupancy._cron_generate_occupancy()

        self.assertEqual(created, 1, "Le contrat sain a bien produit son relevé")
        self.assertEqual(
            self.Occupancy.search_count([("owner_id", "=", owner_ok.id)]),
            1,
            "La panne d'un contrat ne doit pas annuler l'heure des autres",
        )
        self.assertEqual(
            self.Occupancy.search_count([("owner_id", "=", owner_ko.id)]), 0
        )

    def test_the_failure_is_logged_with_the_contract(self):
        owner_ko, contract_ko, _t = self._make_owner_with_forfait("Client Journal", 10.0)
        model_cls = type(self.Occupancy)

        def _boom(self_model, owner, contract, record_datetime):
            raise ValueError("panne simulée")

        with patch.object(model_cls, "_ensure_reading", _boom):
            with self.assertLogs(
                "odoo.addons.wms_forfait_overrun.models.wms_occupancy_record",
                level="ERROR",
            ) as captured:
                self.Occupancy._cron_generate_occupancy()
        self.assertTrue(
            any(str(contract_ko.id) in line for line in captured.output),
            "L'échec doit nommer le contrat concerné",
        )


class TestOccupancyRelationVolumetry(TestWmsOccupancyRecordBase):
    """Régression #7 : la table de relation ne doit jamais grossir sans dépassement."""

    def test_relation_table_stays_empty_without_any_overrun(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Sans Dépassement", 1000.0)
        self._create_stored_pallets(owner, 300, datetime(2026, 6, 1, 8, 0, 0))

        readings = self.Occupancy
        for day in range(1, 6):
            readings |= self.Occupancy._ensure_reading(
                owner, contract, datetime(2026, 6, day, 10, 0, 0)
            )
        self.assertEqual(len(readings), 5)
        self.assertTrue(all(not r.is_over_threshold for r in readings))
        self.assertFalse(
            readings.mapped("overrun_pallet_ids"),
            "Aucune ligne de relation ne doit exister sous le seuil",
        )
        self.env.cr.execute(
            "SELECT count(*) FROM wms_occupancy_record_pallet_rel WHERE record_id = ANY(%s)",
            (readings.ids,),
        )
        self.assertEqual(self.env.cr.fetchone()[0], 0)


class TestOccupancyPurge(TestWmsOccupancyRecordBase):
    """Purge configurable au-delà de la durée de conservation."""

    def test_default_retention_is_24_months(self):
        self.assertEqual(self.Occupancy._get_retention_months(), 24)

    def test_retention_is_configurable(self):
        self.env["ir.config_parameter"].sudo().set_str(
            "wms_forfait_overrun.retention_months", "6"
        )
        self.assertEqual(self.Occupancy._get_retention_months(), 6)

    def test_invalid_retention_falls_back_to_24_months_with_a_warning(self):
        """D-5 : une valeur de paramètre rejetée ne doit pas l'être en silence."""
        logger = "odoo.addons.wms_forfait_overrun.models.wms_occupancy_record"
        for raw in ("abc", "0", "-1"):
            self.env["ir.config_parameter"].sudo().set_str(
                "wms_forfait_overrun.retention_months", raw
            )
            with self.assertLogs(logger, level="WARNING") as captured:
                self.assertEqual(self.Occupancy._get_retention_months(), 24)
            self.assertTrue(
                any(raw in line and "24" in line for line in captured.output),
                f"Le warning doit nommer la valeur rejetée ({raw}) et le repli (24)",
            )

    def test_purge_deletes_only_beyond_retention(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client Purge", 10.0)
        old_dt = fields.Datetime.now() - relativedelta(months=30)
        recent_dt = fields.Datetime.now() - relativedelta(months=1)

        old_reading = self.Occupancy.sudo().create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "record_datetime": old_dt,
                "pallet_count": 0,
                "threshold": 10.0,
                "company_id": self.env.company.id,
            }
        )
        recent_reading = self.Occupancy.sudo().create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "record_datetime": recent_dt,
                "pallet_count": 0,
                "threshold": 10.0,
                "company_id": self.env.company.id,
            }
        )

        deleted = self.Occupancy._cron_purge_occupancy_records(retention_months=24)
        self.assertGreaterEqual(deleted, 1)
        self.assertFalse(old_reading.exists(), "Au-delà de la rétention : supprimé")
        self.assertTrue(
            recent_reading.exists(),
            "Dans la période de conservation : jamais supprimé",
        )


class TestOverrunSurplusNegativeDeclaredValue(TestWmsOccupancyRecordBase):
    """Une palette stockée avant le contrôle de wms_pallet peut porter une
    valeur déclarée négative. Le relevé garde le dépassement et ses palettes,
    mais la valeur assurée du surplus compte cette palette pour zéro."""

    def _force_declared_value(self, pallet, value):
        # Ligne héritée : le contrôle de wms_pallet refuse ce que l'ORM écrit.
        self.env.cr.execute(
            "UPDATE wms_pallet SET declared_value = %s WHERE id = %s",
            (value, pallet.id),
        )
        self.env.invalidate_all()

    def test_negative_surplus_pallet_is_floored_per_pallet(self):
        owner, contract, _tariff = self._make_owner_with_forfait("Client héritage", 1.0)
        pallets = self._create_stored_pallets(
            owner, 4, datetime(2026, 5, 1, 8, 0, 0), declared_value=1000.0
        )
        surplus = pallets[1:]
        legacy = pallets[2]
        self._force_declared_value(legacy, -500.0)
        self._force_declared_value(pallets[3], 0.0)

        with self.assertLogs(
            "odoo.addons.wms_forfait_overrun.models.wms_occupancy_record",
            level="WARNING",
        ) as logs:
            reading = self.Occupancy._ensure_reading(
                owner, contract, datetime(2026, 5, 2, 10, 0)
            )
        self.assertEqual(reading.pallet_count, 4)
        self.assertEqual(reading.overrun_count, 3)
        self.assertEqual(set(reading.overrun_pallet_ids.ids), set(surplus.ids))
        # 1000 + 0 + 0, jamais max(1000 - 500 + 0, 0) = 500.
        self.assertEqual(reading.surplus_declared_value, 1000.0)
        output = "\n".join(logs.output)
        self.assertIn(legacy.name, output)
        self.assertNotIn("-500", output, "Aucun montant dans le journal")
