# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Règle fin de mois paramétrable."""

from datetime import date

from psycopg2 import IntegrityError

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tools import mute_logger

# Table d'exemples de la règle, transcrite telle quelle. Juin 2026 compte 30 jours.
# Colonnes : jour, tarif attendu en « 7 derniers jours », en « 10 derniers jours ».
SECTION_6_EXAMPLES = [
    (3, "normal", "normal"),
    (15, "normal", "normal"),
    (20, "normal", "normal"),
    (21, "normal", "reduced"),
    (22, "normal", "reduced"),
    (23, "normal", "reduced"),
    (24, "reduced", "reduced"),
    (28, "reduced", "reduced"),
    (30, "reduced", "reduced"),
]


class TestLateRule(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Config = cls.env["wms.tariff.config"]
        cls.partner = cls.env["res.partner"].create({"name": "Client Fin de mois"})

    def _threshold(self, rule, year, month, fixed_day=23):
        config = self.Config.new({
            "late_rule": rule,
            "late_rule_fixed_day": fixed_day,
        })
        return config._wms_get_late_threshold_day(rule, year, month)

    def _regime(self, rule, year, month, day, fixed_day=23):
        """Passe par la MÊME méthode que la facturation, jamais par une copie.

        La première version de ce fichier réimplémentait la comparaison dans le
        test. Résultat : les 39 tests étaient verts alors qu'un jour fixe hors
        bornes faisait tomber le calcul réel. Un test qui recopie la logique
        qu'il prétend vérifier ne vérifie rien.
        """
        config = self.Config.new({
            "late_rule": rule,
            "late_rule_fixed_day": fixed_day,
        })
        threshold_date = config._wms_get_late_threshold_date(
            rule, date(year, month, 1)
        )
        if threshold_date is None:
            return "normal"
        return "reduced" if date(year, month, day) >= threshold_date else "normal"

    # ------------------------------------------------------------------
    # 1. Non-régression : le comportement historique doit être préservé
    # ------------------------------------------------------------------
    # La règle par défaut (jour fixe 23) est la donnée du déploiement :
    # test_fixed_day_23_is_the_default est dans la recette du déploiement. Ici, le jour fixe
    # est toujours posé.
    def test_fixed_day_23_threshold_is_unchanged_every_month(self):
        """La règle historique disait « après le 23 » : réduit dès le 24.

        Le seuil renvoyé est le premier jour réduit, donc 24. Le retenir à 23
        décalerait toute la facturation d'un jour sur les contrats existants —
        la régression la plus grave de cette tâche.
        """
        for month in range(1, 13):
            self.assertEqual(
                self._threshold("fixed_day_23", 2026, month), 24,
                f"Le premier jour réduit historique est le 24 en mois {month}",
            )

    def test_day_23_stays_at_the_standard_rate(self):
        self.assertEqual(self._regime("fixed_day_23", 2026, 6, 23), "normal")
        self.assertEqual(self._regime("fixed_day_23", 2026, 6, 24), "reduced")

    # ------------------------------------------------------------------
    # 2. La table d'exemples de la règle (FLOW-013, UAT-03)
    # ------------------------------------------------------------------
    def test_month_end_example_table_seven_days(self):
        for day, expected_7, _expected_10 in SECTION_6_EXAMPLES:
            self.assertEqual(
                self._regime("last_7_days", 2026, 6, day), expected_7,
                f"{day}/06 en « 7 derniers jours » doit être {expected_7}",
            )

    def test_month_end_example_table_ten_days(self):
        for day, _expected_7, expected_10 in SECTION_6_EXAMPLES:
            self.assertEqual(
                self._regime("last_10_days", 2026, 6, day), expected_10,
                f"{day}/06 en « 10 derniers jours » doit être {expected_10}",
            )

    def test_june_thresholds_match_the_table(self):
        self.assertEqual(self._threshold("last_7_days", 2026, 6), 24)
        self.assertEqual(self._threshold("last_10_days", 2026, 6), 21)

    # ------------------------------------------------------------------
    # 3. Le seuil suit la longueur du mois (INV-020)
    # ------------------------------------------------------------------
    def test_threshold_follows_month_length(self):
        cases = [
            (2026, 2, 28, 22, 19),   # février commun
            (2028, 2, 29, 23, 20),   # février bissextile
            (2026, 4, 30, 24, 21),   # avril
            (2026, 5, 31, 25, 22),   # mai
        ]
        for year, month, length, expect_7, expect_10 in cases:
            self.assertEqual(
                self._threshold("last_7_days", year, month), expect_7,
                f"{month}/{year} ({length} j) : seuil 7 derniers jours",
            )
            self.assertEqual(
                self._threshold("last_10_days", year, month), expect_10,
                f"{month}/{year} ({length} j) : seuil 10 derniers jours",
            )

    def test_seven_last_days_really_spans_seven_days(self):
        """Le seuil doit inclure exactement 7 jours, bornes comprises."""
        import calendar
        for year, month in ((2026, 2), (2028, 2), (2026, 4), (2026, 5)):
            length = calendar.monthrange(year, month)[1]
            threshold = self._threshold("last_7_days", year, month)
            self.assertEqual(
                length - threshold + 1, 7,
                f"{month}/{year} : la fenêtre doit couvrir 7 jours",
            )
            threshold_10 = self._threshold("last_10_days", year, month)
            self.assertEqual(length - threshold_10 + 1, 10)

    # ------------------------------------------------------------------
    # 4. Règle « aucune » (INV-019)
    # ------------------------------------------------------------------
    def test_no_rule_means_standard_rate_always(self):
        for day in (1, 15, 23, 28, 30):
            self.assertEqual(
                self._regime("none", 2026, 6, day), "normal",
                "Sans règle, le tarif normal s'applique quelle que soit la date",
            )

    def test_no_rule_returns_no_threshold(self):
        self.assertIsNone(self._threshold("none", 2026, 6))

    # ------------------------------------------------------------------
    # 5bis. Chemin d'erreur (FLOW-013) : un late_rule inconnu ne doit
    # jamais retomber silencieusement sur le tarif normal.
    # ------------------------------------------------------------------
    def test_unknown_late_rule_raises_explicit_error(self):
        """Un late_rule non reconnu doit lever, pas retomber sur `none`.

        `_wms_get_late_threshold_day` est une méthode publique, appelée
        depuis la facturation et destinée à être réutilisée par TASK-057 :
        un appelant qui passe une valeur invalide doit obtenir un plantage
        explicite, jamais un tarif normal silencieux qui masquerait le bug.
        """
        config = self.Config.new({"late_rule": "fixed_day_23"})
        with self.assertRaises(UserError):
            config._wms_get_late_threshold_day("last_15_days", 2026, 6)

    # ------------------------------------------------------------------
    # 5. Arbitrage retenu au 21 sans livraison
    # ------------------------------------------------------------------
    def test_fixed_day_is_configurable(self):
        self.assertEqual(self._threshold("fixed_day_23", 2026, 6, fixed_day=21), 22)

    # ------------------------------------------------------------------
    # Cas limites
    # ------------------------------------------------------------------
    def test_entry_on_first_and_last_day(self):
        self.assertEqual(self._regime("last_7_days", 2026, 6, 1), "normal")
        self.assertEqual(self._regime("last_7_days", 2026, 6, 30), "reduced")

    def test_no_constant_23_left_in_the_computation_path(self):
        """La constante historique ne doit plus décider de rien.

        Une constante oubliée produirait un système qui obéit au paramètre en
        apparence et au 23 en réalité — un écart invisible en recette.
        """
        import inspect
        from odoo.addons.wms_3pl_billing.models import contract_line
        source = inspect.getsource(contract_line)
        self.assertNotIn(
            "day=23", source,
            "Un seuil 23 codé en dur subsiste dans contract_line",
        )
        self.assertNotIn("rule_23_enabled", source)

    def test_threshold_is_displayed_for_the_current_month(self):
        config = self.Config.create({
            "contract_id": self._contract().id,
            "late_rule": "last_7_days",
        })
        self.assertTrue(
            config.late_threshold_day_display,
            "Le seuil dynamique doit rester lisible en configuration",
        )

    def _contract(self):
        return self.env["contract.contract"].create({
            "name": "Contrat test fin de mois",
            "partner_id": self.partner.id,
        })

    def _storage_tariff(self, late_rule, late_rate):
        # Un client par tarif : un client n'a qu'un contrat de facturation actif.
        partner = self.env["res.partner"].create(
            {"name": f"Client tarif réduit {late_rule} {late_rate}"}
        )
        contract = self.env["contract.contract"].create(
            {"name": "Contrat tarif réduit", "partner_id": partner.id}
        )
        return self.Config.create({
            "contract_id": contract.id,
            "tariff_model": "storage",
            "rate_storage": 45.0,
            "late_rule": late_rule,
            "rate_storage_late": late_rate,
        })

    def test_an_active_rule_needs_a_positive_late_rate(self):
        """Sonde : règle active, tarif réduit à 0 et toutes les palettes
        tardives, le mois était facturé 0 au lieu de 180 (décision du
        20 octobre 2026)."""
        for rule in ("last_7_days", "last_10_days", "fixed_day_23"):
            with self.subTest(rule=rule):
                tariff = self._storage_tariff(rule, 0.0)
                with self.assertRaises(ValidationError):
                    tariff.action_validate()
                self.assertEqual(tariff.validation_state, "draft")
        # Sans règle, le tarif réduit n'est jamais lu ; avec un tarif réduit
        # positif, la règle se valide.
        for rule, late_rate in (("none", 0.0), ("last_7_days", 35.0)):
            with self.subTest(rule=rule, late_rate=late_rate):
                tariff = self._storage_tariff(rule, late_rate)
                tariff.action_validate()
                self.assertEqual(tariff.validation_state, "validated")

    # ------------------------------------------------------------------
    # Bornes du jour fixe — le défaut que 39 tests verts avaient laissé passer
    # ------------------------------------------------------------------
    @mute_logger("odoo.sql_db")
    def test_fixed_day_out_of_range_is_refused_by_the_database(self):
        """Un jour fixe hors bornes ne doit pas pouvoir être enregistré.

        Le champ invite explicitement à être modifié. À 31, le seuil vaut 32 et
        la construction de la date levait `day is out of range for month` **au
        milieu du calcul de facturation** : le cron mourait au lieu de facturer.
        """
        for bad_day in (0, -1, 29, 31, 99):
            with self.assertRaises(IntegrityError, msg=f"jour {bad_day}"):
                with self.env.cr.savepoint():
                    self.Config.create({
                        "contract_id": self._contract().id,
                        "late_rule": "fixed_day_23",
                        "late_rule_fixed_day": bad_day,
                    })

    def test_threshold_date_is_none_when_the_window_falls_outside_the_month(self):
        """Février commun : un seuil au 29 n'existe pas, la fenêtre est vide.

        Le tarif normal s'applique alors — ce qui est correct et, surtout, ne
        plante pas.
        """
        config = self.Config.new({
            "late_rule": "fixed_day_23", "late_rule_fixed_day": 28,
        })
        self.assertIsNone(
            config._wms_get_late_threshold_date("fixed_day_23", date(2026, 2, 1))
        )
        self.assertEqual(self._regime("fixed_day_23", 2026, 2, 28, fixed_day=28),
                         "normal")

    def test_threshold_date_never_raises_on_any_month_and_any_valid_day(self):
        """Balayage complet : aucune combinaison admise ne doit lever."""
        for year in (2026, 2028):
            for month in range(1, 13):
                for fixed_day in range(1, 29):
                    config = self.Config.new({
                        "late_rule": "fixed_day_23",
                        "late_rule_fixed_day": fixed_day,
                    })
                    for rule in ("none", "last_7_days", "last_10_days",
                                 "fixed_day_23"):
                        config._wms_get_late_threshold_date(
                            rule, date(year, month, 1)
                        )
