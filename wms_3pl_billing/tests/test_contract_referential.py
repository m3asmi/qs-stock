# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-074 — le référentiel contractuel.

La création du client est l'étape zéro : aucun flux régulier ne
s'ouvre sans fiche client, contrat et tarifs. Ces tests couvrent les champs
du référentiel et les trois invariants qui les rendent opposables.

- INV-105 — le code client est unique (FLOW-071)
- INV-106 — le tarif forfait validé d'un contrat Forfaitaire porte montant
  mensuel et tarif de dépassement ; celui d'un contrat non forfaitaire n'y
  est pas tenu (FLOW-072)
- INV-107 — le taux de couverture est hérité de la société par défaut et
  reste surchargeable par contrat (la valeur 0,17 % livrée au déploiement est
  vérifiée par la recette du déploiement)
"""

import datetime

from freezegun import freeze_time
from psycopg2 import IntegrityError

from odoo.exceptions import ValidationError
from odoo.tests import common, tagged
from odoo.tools import mute_logger


@tagged("post_install", "-at_install")
class TestContractReferential(common.TransactionCase):
    #: Taux de couverture posé sur la société par ces tests. Le défaut livré au
    #: déploiement (0,17 %) est sa donnée, vérifiée par la recette du déploiement.
    COMPANY_RISK_RATE = 0.29

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.wms_taux_assurance = cls.COMPANY_RISK_RATE
        cls.partner = cls.env["res.partner"].create(
            {"name": "Client 3PL Alpha", "wms_client_code": "CLI-ALPHA"}
        )

    def _category_vals(self, name, code):
        """Valeurs de catégorie valables avec ou sans ``wms_onssa_ma``.

        ``wms.zone.category`` est défini par ``wms_zone_constraint`` sans
        champ ``code`` ; ``wms_onssa_ma`` l'ajoute et le rend obligatoire.
        Aucun des deux n'est une dépendance de ce module, et la suite
        s'exécute dans les deux configurations — d'où la garde sur le champ
        plutôt qu'une valeur inconditionnelle.
        """
        vals = {"name": name}
        if "code" in self.env["wms.zone.category"]._fields:
            vals["code"] = code
        return vals

    def _new_contract(self, **overrides):
        vals = {
            "name": "Contrat Alpha",
            "partner_id": self.partner.id,
            "wms_contract_type": "non_forfaitaire",
            "wms_date_start": datetime.date(2026, 1, 1),
            "wms_date_end": datetime.date(2026, 12, 31),
        }
        vals.update(overrides)
        return self.env["contract.contract"].create(vals)

    # ── Les champs du référentiel existent, du bon côté de la frontière ──────────

    def test_partner_carries_identification_and_commercial_fields(self):
        """Identité et commercial vivent sur res.partner."""
        fields = self.env["res.partner"]._fields
        for name in ("wms_client_code", "wms_client_category", "wms_client_level"):
            self.assertIn(name, fields, "res.partner doit porter %s" % name)

    def test_contract_carries_contractual_and_billing_fields(self):
        """Contractuel, palette et facturation vivent sur contract.contract."""
        fields = self.env["contract.contract"]._fields
        for name in (
            "wms_contract_type",
            "wms_date_start",
            "wms_date_end",
            "wms_tacit_renewal",
            "wms_general_conditions",
            "wms_particular_conditions",
            "wms_allowed_category_ids",
            "wms_pallet_dimension_ids",
            "wms_risk_coverage_rate",
        ):
            self.assertIn(name, fields, "contract.contract doit porter %s" % name)

    def test_recommended_level_is_not_required(self):
        """Le référentiel classe « Niveau / importance » Recommandé, donc optionnel."""
        self.assertFalse(self.env["res.partner"]._fields["wms_client_level"].required)

    def test_obligatoire_fields_are_not_model_required_by_design(self):
        """L'obligation du référentiel n'est pas portée par ``required`` au modèle.

        Traduire littéralement « Obligatoire → required » casserait deux
        exigences de la tâche elle-même. Sur ``res.partner``, un champ 3PL
        requis bloquerait la création de tout contact non 3PL — or la fiche
        partenaire porte tous les contacts de la base. Sur
        ``contract.contract``, il rendrait non enregistrable chaque contrat
        déjà en base, ce que la régression « les contrats existants restent
        valides » interdit explicitement.

        L'obligation est donc portée là où elle n'a pas d'effet rétroactif :
        par les contraintes Python d'INV-105 et INV-106 pour ce qui est
        réellement opposable. Ce test
        fige cette décision pour qu'elle ne se reperde pas en dérive
        silencieuse.
        """
        partner_fields = self.env["res.partner"]._fields
        contract_fields = self.env["contract.contract"]._fields
        for name in ("wms_client_code", "wms_client_category"):
            self.assertFalse(
                partner_fields[name].required,
                "%s requis bloquerait tout contact non 3PL" % name,
            )
        for name in (
            "wms_contract_type",
            "wms_date_start",
            "wms_date_end",
            "wms_allowed_category_ids",
            "wms_pallet_dimension_ids",
        ):
            self.assertFalse(
                contract_fields[name].required,
                "%s requis invaliderait les contrats déjà en base" % name,
            )

    # ── INV-105 / FLOW-071 — le code client est unique ───────────────────

    def test_client_code_is_unique(self):
        """Deux clients ne peuvent pas partager le même code (INV-105)."""
        with self.assertRaises(ValidationError):
            self.env["res.partner"].create(
                {"name": "Client 3PL Beta", "wms_client_code": "CLI-ALPHA"}
            )

    def test_duplicate_code_refusal_names_the_existing_holder(self):
        """FLOW-071 — la sortie nomme le client déjà porteur du code.

        La règle exige « un refus nommant le client déjà porteur du code » ;
        un « valeur déjà prise » anonyme ne satisfait pas le flow goal.
        """
        with self.assertRaises(ValidationError) as caught:
            self.env["res.partner"].create(
                {"name": "Client 3PL Beta", "wms_client_code": "CLI-ALPHA"}
            )
        message = str(caught.exception)
        self.assertIn("Client 3PL Alpha", message)
        self.assertIn("CLI-ALPHA", message)

    @mute_logger("odoo.sql_db")
    def test_client_code_uniqueness_survives_a_direct_sql_write(self):
        """La garantie tient sous SQL direct, où aucun contrôle Python ne court.

        C'est la raison pour laquelle la Décision 23 refuse une contrainte
        Python *seule* : le contrôle nommant le porteur est une couche
        au-dessus de la base, jamais un substitut.
        """
        other = self.env["res.partner"].create({"name": "Client 3PL Gamma"})
        with self.assertRaises(IntegrityError):
            with self.env.cr.savepoint():
                self.env.cr.execute(
                    "UPDATE res_partner SET wms_client_code = %s WHERE id = %s",
                    ("CLI-ALPHA", other.id),
                )

    def test_client_code_uniqueness_is_enforced_in_postgres(self):
        """La garantie est une contrainte de base, pas un test d'écran.

        Sous Odoo 19 un ``_sql_constraints`` en liste de tuples est
        silencieusement ignoré : la présence réelle se constate dans
        ``pg_constraint``, jamais par lecture du code.
        """
        self.env.cr.execute(
            """
            SELECT 1 FROM pg_constraint
            WHERE conrelid = 'res_partner'::regclass
              AND contype = 'u'
              AND pg_get_constraintdef(oid) ILIKE '%%wms_client_code%%'
            """
        )
        self.assertTrue(
            self.env.cr.fetchone(),
            "INV-105 exige une contrainte d'unicité réellement installée",
        )

    def test_empty_client_codes_do_not_collide(self):
        """Un client sans code reste créable, et plusieurs coexistent."""
        first = self.env["res.partner"].create({"name": "Sans code 1"})
        second = self.env["res.partner"].create({"name": "Sans code 2"})
        self.assertFalse(first.wms_client_code)
        self.assertFalse(second.wms_client_code)

    # ── INV-106 / FLOW-072 — le forfait impose ses montants ──────────────
    # Les montants se lisent là où la facturation les lit : la version
    # validée du modèle tarifaire « forfait » (forfait_amount, rate_overflow).

    def _forfait_version(self, contract, **overrides):
        vals = {
            "contract_id": contract.id,
            "tariff_model": "forfait",
            "forfait_amount": 5000.0,
            "forfait_threshold": 900.0,
            "rate_overflow": 12.0,
        }
        vals.update(overrides)
        return self.env["wms.tariff.config"].create(vals)

    def test_contract_header_carries_no_tariff(self):
        """Les prix ne se saisissent qu'une fois : lignes et versions tarifaires."""
        fields = self.env["contract.contract"]._fields
        for name in (
            "wms_handling_tariff",
            "wms_storage_tariff",
            "wms_forfait_monthly_amount",
            "wms_forfait_overrun_tariff",
        ):
            self.assertNotIn(name, fields)

    def test_forfait_version_requires_monthly_amount(self):
        """Contrat Forfaitaire, tarif forfait sans montant mensuel → refus."""
        contract = self._new_contract(
            name="Contrat Forfait incomplet", wms_contract_type="forfaitaire"
        )
        version = self._forfait_version(contract, forfait_amount=0.0)
        with self.assertRaises(ValidationError):
            version.action_validate()

    def test_forfait_version_requires_overrun_tariff_too(self):
        """Contrat Forfaitaire, tarif forfait sans tarif de dépassement → refus."""
        contract = self._new_contract(
            name="Contrat Forfait sans dépassement", wms_contract_type="forfaitaire"
        )
        version = self._forfait_version(contract, rate_overflow=0.0)
        with self.assertRaises(ValidationError):
            version.action_validate()

    def test_forfait_version_requires_pallet_threshold(self):
        """Exemple du CDC (170 000 DH, 900 palettes incluses, 260 DH au-delà),
        seuil laissé à zéro → refus : tout le volume partirait en dépassement
        en plus du forfait. Saisi, le même tarif est accepté."""
        contract = self._new_contract(
            name="Contrat Forfait sans seuil", wms_contract_type="forfaitaire"
        )
        version = self._forfait_version(
            contract, forfait_amount=170000.0, forfait_threshold=0.0, rate_overflow=260.0
        )
        with self.assertRaisesRegex(ValidationError, "pallet threshold"):
            version.action_validate()
        version.forfait_threshold = 900.0
        version.action_validate()
        self.assertEqual(version.validation_state, "validated")

    def test_switching_to_forfait_without_threshold_is_refused(self):
        """La bascule vers Forfaitaire vérifie aussi le seuil."""
        contract = self._new_contract(name="Contrat qui bascule sans seuil")
        self._forfait_version(contract, forfait_threshold=0.0).action_validate()
        with self.assertRaises(ValidationError):
            contract.write({"wms_contract_type": "forfaitaire"})

    def test_complete_forfait_version_is_accepted(self):
        """Forfaitaire et tarif forfait complet → accepté."""
        contract = self._new_contract(
            name="Contrat Forfait complet", wms_contract_type="forfaitaire"
        )
        version = self._forfait_version(contract)
        version.action_validate()
        self.assertEqual(version.validation_state, "validated")

    def test_forfait_contract_is_created_before_its_tariff(self):
        """Le contrat précède ses versions tarifaires : il naît sans montant."""
        contract = self._new_contract(
            name="Contrat Forfait nu", wms_contract_type="forfaitaire"
        )
        self.assertEqual(contract.wms_contract_type, "forfaitaire")

    def test_non_forfait_version_is_accepted_without_forfait_amounts(self):
        """Non forfaitaire : son tarif forfait n'est pas tenu aux montants."""
        contract = self._new_contract(name="Contrat au réel")
        version = self._forfait_version(contract, forfait_amount=0.0, rate_overflow=0.0)
        version.action_validate()
        self.assertEqual(version.validation_state, "validated")

    def test_switching_to_forfait_with_an_incomplete_tariff_is_refused(self):
        """La bascule vérifie le tarif forfait validé, pas rétroactivement."""
        contract = self._new_contract(name="Contrat qui bascule")
        self._forfait_version(contract, rate_overflow=0.0).action_validate()
        with self.assertRaises(ValidationError):
            contract.write({"wms_contract_type": "forfaitaire"})

    def test_switching_to_forfait_checks_superseded_versions_too(self):
        """Une version remplacée reste facturée pour ses mois passés."""
        contract = self._new_contract(name="Contrat qui bascule, passé incomplet")
        with freeze_time("2026-05-10 12:00:00"):
            old = self._forfait_version(contract, rate_overflow=0.0)
            old.action_validate()
        action = old.action_new_version()
        new = self.env["wms.tariff.config"].browse(action["res_id"])
        new.write({"rate_overflow": 12.0})
        with freeze_time("2026-05-20 12:00:00"):
            new.action_validate()
        with freeze_time("2026-10-15 12:00:00"), self.assertRaises(ValidationError):
            contract.write({"wms_contract_type": "forfaitaire"})

    def test_switching_to_forfait_with_a_complete_tariff_is_accepted(self):
        contract = self._new_contract(name="Contrat qui bascule complet")
        self._forfait_version(contract).action_validate()
        contract.write({"wms_contract_type": "forfaitaire"})
        self.assertEqual(contract.wms_contract_type, "forfaitaire")

    # ── INV-107 — le taux de couverture ──────────────────────────────────

    def test_risk_coverage_rate_defaults_to_company_rate(self):
        """Le taux du contrat est, par défaut, hérité de la société (INV-107)."""
        contract = self._new_contract(name="Contrat taux par défaut")
        self.assertAlmostEqual(
            contract.wms_risk_coverage_rate,
            contract.company_id.wms_taux_assurance,
            places=4,
        )
        self.assertAlmostEqual(
            contract.wms_risk_coverage_rate, self.COMPANY_RISK_RATE, places=4
        )

    def test_risk_coverage_rate_is_overridable_per_contract(self):
        """Le contrat surcharge le défaut société sans le supprimer (INV-107)."""
        company = self.env.company
        contract = self._new_contract(
            name="Contrat taux négocié", wms_risk_coverage_rate=0.25
        )
        self.assertAlmostEqual(contract.wms_risk_coverage_rate, 0.25, places=4)
        self.assertAlmostEqual(
            company.wms_taux_assurance, self.COMPANY_RISK_RATE, places=4
        )

    def test_risk_coverage_rate_follows_the_contract_company_not_the_active_one(self):
        """INV-107 — le taux suit la société du contrat (MEDIUM-4).

        Un contrat créé pour une société dont le taux diffère ne doit pas
        hériter du taux de la société active de l'utilisateur. Sans ce test,
        l'assertion sur le défaut passe tautologiquement en mono-société.
        """
        other_company = self.env["res.company"].create(
            {"name": "Logistique Sud", "wms_taux_assurance": 0.42}
        )
        self.assertNotEqual(
            other_company.wms_taux_assurance, self.env.company.wms_taux_assurance
        )
        contract = self._new_contract(
            name="Contrat autre société", company_id=other_company.id
        )
        self.assertAlmostEqual(contract.wms_risk_coverage_rate, 0.42, places=4)

    def test_company_has_a_single_insurance_rate(self):
        """INV-107 — la société n'a qu'un taux, celui des paramètres.

        L'ancien nom ``wms_insurance_rate``, qu'une couche client écrit encore,
        lit et écrit ce même taux : les deux ne peuvent plus diverger.
        """
        company = self.env["res.company"].create(
            {"name": "Logistique Ouest", "wms_insurance_rate": 0.21}
        )
        self.assertAlmostEqual(company.wms_taux_assurance, 0.21, places=4)
        company.wms_taux_assurance = 0.17
        self.assertAlmostEqual(company.wms_insurance_rate, 0.17, places=4)
        contract = self._new_contract(
            name="Contrat société Ouest", company_id=company.id
        )
        self.assertAlmostEqual(contract.wms_risk_coverage_rate, 0.17, places=4)

    def test_negative_risk_coverage_rate_is_refused(self):
        """Un taux négatif n'a pas de sens métier."""
        with self.assertRaises(ValidationError):
            self._new_contract(name="Contrat taux négatif", wms_risk_coverage_rate=-1.0)

    # ── Palette et catégories — des référentiels, jamais du texte libre ──

    def test_pallet_dimensions_come_from_the_reference_model(self):
        """Les dimensions sont une liste, adossée à wms.pallet.dimension."""
        field = self.env["contract.contract"]._fields["wms_pallet_dimension_ids"]
        self.assertEqual(field.comodel_name, "wms.pallet.dimension")

    def test_euro_dimension_carries_the_standard_measurements(self):
        """L'Euro palette est renseignée aux cotes standard."""
        euro = self.env.ref("wms_pallet.pallet_dimension_euro")
        self.assertEqual(euro.length_mm, 1200)
        self.assertEqual(euro.width_mm, 800)
        self.assertEqual(euro.height_mm, 1800)
        self.assertEqual(euro.thickness_mm, 144)
        self.assertAlmostEqual(euro.empty_weight_kg, 25.0, places=2)

    def test_dimension_list_is_usable_with_euro_alone(self):
        """Une US absente ne casse rien : la liste reste utilisable."""
        euro = self.env.ref("wms_pallet.pallet_dimension_euro")
        contract = self._new_contract(
            name="Contrat Euro seul",
            wms_pallet_dimension_ids=[(6, 0, euro.ids)],
        )
        self.assertEqual(contract.wms_pallet_dimension_ids, euro)

    def test_allowed_categories_are_a_multi_selection_on_the_contract(self):
        """Le périmètre sanitaire est porté par le contrat, en multi-choix."""
        field = self.env["contract.contract"]._fields["wms_allowed_category_ids"]
        self.assertEqual(field.type, "many2many")
        self.assertEqual(field.comodel_name, "wms.zone.category")

    def test_contract_accepts_several_allowed_categories(self):
        """« plusieurs choix possibles »."""
        categories = self.env["wms.zone.category"].create(
            [
                self._category_vals("Produits secs", "TASK074_SECS"),
                self._category_vals("Produits frais", "TASK074_FRAIS"),
            ]
        )
        contract = self._new_contract(
            name="Contrat multi-catégories",
            wms_allowed_category_ids=[(6, 0, categories.ids)],
        )
        self.assertEqual(len(contract.wms_allowed_category_ids), 2)

    # ── Reconduction tacite ──────────────────────────────────────────────

    def test_tacit_renewal_extends_the_end_date_by_an_identical_period(self):
        """La reconduction prolonge d'une période *identique*, à la date exacte.

        La période contractuelle est inclusive de ses deux bornes :
        2026-01-01 → 2026-12-31 est un an, pas 364 jours. Un contrat annuel
        reconduit doit donc finir le 2027-12-31 — une arithmétique en
        timedelta perdrait un jour à chaque cycle.
        """
        contract = self._new_contract(
            name="Contrat reconductible", wms_tacit_renewal=True
        )
        contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_date_end, datetime.date(2027, 12, 31))

    def test_tacit_renewal_does_not_drift_over_successive_cycles(self):
        """Dix reconductions ne perdent pas dix jours."""
        contract = self._new_contract(
            name="Contrat reconduit dix fois", wms_tacit_renewal=True
        )
        for _cycle in range(10):
            contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_date_end, datetime.date(2036, 12, 31))

    def test_tacit_renewal_crosses_a_leap_year_without_losing_a_day(self):
        """Une année bissextile ne décale pas la date de fin."""
        contract = self._new_contract(
            name="Contrat bissextile",
            wms_tacit_renewal=True,
            wms_date_start=datetime.date(2024, 1, 1),
            wms_date_end=datetime.date(2024, 12, 31),
        )
        contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_date_end, datetime.date(2025, 12, 31))

    def test_monthly_contract_renews_without_drifting(self):
        """Un terme non annuel ne doit pas dériver non plus.

        Le terme se mesure entre les bornes ouvrantes de deux périodes
        consécutives : ajouter le terme directement à la fin courante ne
        coïncide que sur les termes annuels. Un contrat mensuel y perdrait
        trois jours dès le deuxième cycle et ne les rattraperait jamais.
        """
        contract = self._new_contract(
            name="Contrat mensuel",
            wms_tacit_renewal=True,
            wms_date_start=datetime.date(2026, 1, 1),
            wms_date_end=datetime.date(2026, 1, 31),
        )
        contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_date_end, datetime.date(2026, 2, 28))
        for _cycle in range(3):
            contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_date_end, datetime.date(2026, 5, 31))

    def test_six_month_contract_renews_on_the_calendar(self):
        """Un semestriel reconduit reste sur la borne de fin de semestre."""
        contract = self._new_contract(
            name="Contrat semestriel",
            wms_tacit_renewal=True,
            wms_date_start=datetime.date(2026, 1, 1),
            wms_date_end=datetime.date(2026, 6, 30),
        )
        contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_date_end, datetime.date(2026, 12, 31))
        contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_date_end, datetime.date(2027, 6, 30))

    def test_editing_the_start_date_after_a_renewal_never_moves_the_end_back(self):
        """Une reconduction ne peut que prolonger, jamais reculer.

        Le terme est mesuré entre les deux bornes *figées* de la période
        initiale. S'il était dérivé du début courant, avancer la date de
        début au-delà de la fin initiale rendrait un terme négatif et la
        « reconduction » ferait reculer d'un an la date de fin opposable —
        silencieusement, car la contrainte de période ne la verrait pas.
        """
        contract = self._new_contract(
            name="Contrat au début modifié", wms_tacit_renewal=True
        )
        contract.action_wms_apply_tacit_renewal()
        after_first = contract.wms_date_end
        self.assertEqual(after_first, datetime.date(2027, 12, 31))
        contract.write({"wms_date_start": datetime.date(2027, 6, 1)})
        contract.action_wms_apply_tacit_renewal()
        self.assertGreater(contract.wms_date_end, after_first)
        self.assertEqual(contract.wms_date_end, datetime.date(2028, 12, 31))

    def test_initial_period_bounds_are_frozen_at_the_first_renewal(self):
        """Les deux bornes initiales sont figées, et une seule fois."""
        contract = self._new_contract(
            name="Contrat à bornes figées", wms_tacit_renewal=True
        )
        self.assertFalse(contract.wms_initial_date_start)
        self.assertFalse(contract.wms_initial_date_end)
        contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_initial_date_start, datetime.date(2026, 1, 1))
        self.assertEqual(contract.wms_initial_date_end, datetime.date(2026, 12, 31))
        contract.action_wms_apply_tacit_renewal()
        self.assertEqual(contract.wms_initial_date_start, datetime.date(2026, 1, 1))
        self.assertEqual(contract.wms_initial_date_end, datetime.date(2026, 12, 31))

    def test_moving_a_contract_to_another_company_reapplies_that_company_rate(self):
        """Changer de société change de référentiel tarifaire (LOW-14).

        La surcharge par contrat survit à tout enregistrement ordinaire, mais
        pas à un changement de ``company_id`` — comportement voulu, désormais
        constaté plutôt que supposé.
        """
        other_company = self.env["res.company"].create(
            {"name": "Logistique Est", "wms_taux_assurance": 0.33}
        )
        contract = self._new_contract(
            name="Contrat déplacé", wms_risk_coverage_rate=0.99
        )
        self.assertAlmostEqual(contract.wms_risk_coverage_rate, 0.99, places=4)
        contract.write({"company_id": other_company.id})
        self.assertAlmostEqual(contract.wms_risk_coverage_rate, 0.33, places=4)

    def test_tacit_renewal_is_refused_when_the_box_is_unticked(self):
        """Sans la case, aucune reconduction silencieuse."""
        contract = self._new_contract(name="Contrat non reconductible")
        with self.assertRaises(ValidationError):
            contract.action_wms_apply_tacit_renewal()

    def test_end_date_must_follow_start_date(self):
        """Une période inversée est refusée."""
        with self.assertRaises(ValidationError):
            self._new_contract(
                name="Contrat inversé",
                wms_date_start=datetime.date(2026, 12, 31),
                wms_date_end=datetime.date(2026, 1, 1),
            )

    # ── Régression : le calcul de facturation reste hors périmètre ───────

    def test_existing_contracts_without_the_new_fields_stay_valid(self):
        """Aucun contrat déjà en base ne devient non enregistrable."""
        contract = self.env["contract.contract"].create(
            {"name": "Contrat historique", "partner_id": self.partner.id}
        )
        self.assertTrue(contract.exists())
        contract.write({"name": "Contrat historique renommé"})
        self.assertEqual(contract.name, "Contrat historique renommé")
