# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-077 — Couverture du risque sur dépassement et régularisation
sur la valeur réelle du surplus.

Deux mécanismes se superposent et c'est leur superposition qui est risquée :
l'estimation au prorata, faute de valeur communiquée, puis la correction
quand la valeur réelle arrive. Le défaut à barrer est la double facturation
— réémettre le montant complet au lieu du seul écart — et il est testé
explicitement (FLOW-079).

Sauté si ``wms_forfait_overrun`` n'est pas installé : la qualification du
dépassement lui appartient (TASK-057) et ce périmètre la consomme sans
jamais la refaire.
"""

import datetime
import importlib.util
import pathlib

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common_overrun_billing import TestWmsOverrunBillingBase

# Chiffrage littéral de l'exemple de référence.
CONTRACTUAL_PALLETS = 1000.0
CONTRACTUAL_DECLARED_VALUE = 1000000.0
OVERRUN_PALLETS = 500
RISK_RATE = 0.17
EXPECTED_COVERAGE = 850.00


@tagged("post_install", "-at_install")
class TestWmsOverrunInsuranceBase(TestWmsOverrunBillingBase):
    """Fixtures : contrat forfaitaire, référentiel contractuel, ligne."""

    def setUp(self):
        super().setUp()
        # Ce poste ne concerne qu'un contrat Forfaitaire.
        self.contract.write(
            {
                "wms_contract_type": "forfaitaire",
                "wms_risk_coverage_rate": RISK_RATE,
            }
        )

    def _forfait_tariff(
        self,
        declared_value=CONTRACTUAL_DECLARED_VALUE,
        forfait_threshold=CONTRACTUAL_PALLETS,
    ):
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 5000.0,
                "forfait_threshold": forfait_threshold,
                "rate_overflow": 220.0,
                "forfait_declared_value": declared_value,
            }
        )
        tariff.action_validate()
        return tariff

    def _overrun_insurance_line(self, date_start=None):
        return self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.billing_product.id,
                "name": "Couverture du risque sur dépassement",
                "qty_type": "wms_overrun_insurance",
                "quantity": 1.0,
                # Montant en dirhams porté par la quantité, comme les autres
                # postes monétaires du module.
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": date_start or datetime.date(2026, 1, 1),
            }
        )

    def _reference_series(self, surplus_value=0.0):
        """Le cas de référence : 1 500 palettes atteintes sur un seuil de 1 000."""
        return self._full_series(
            datetime.datetime(2026, 5, 1),
            [OVERRUN_PALLETS] * 60 + [0] * 12,
            threshold=CONTRACTUAL_PALLETS,
            surplus_value=surplus_value,
        )

    def _generate(self, period_start=None, period_end=None):
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract,
            period_start or datetime.date(2026, 5, 1),
            period_end or datetime.date(2026, 5, 3),
        )

    def _coverage_line(self, move):
        return move.invoice_line_ids.filtered(
            lambda line: line.wms_billing_code == "RISK-OVR"
        )


@tagged("post_install", "-at_install")
class TestWmsOverrunInsuranceCalculation(TestWmsOverrunInsuranceBase):
    """FLOW-078, INV-114 — l'exemple chiffré de référence tombe juste."""

    def test_flow_078_reference_example_is_850_dh(self):
        """(500 / 1 000) × 1 000 000 DH × 0,17 % = 850,00 DH."""
        self._forfait_tariff()
        self._overrun_insurance_line()
        self._reference_series()

        move = self._generate()
        line = self._coverage_line(move)

        self.assertEqual(len(line), 1)
        self.assertAlmostEqual(line.quantity, EXPECTED_COVERAGE, places=2)
        self.assertAlmostEqual(line.price_subtotal, EXPECTED_COVERAGE, places=2)
        # La base est bien l'estimation au prorata, pas une valeur réelle.
        self.assertEqual(line.wms_surplus_basis, "estimated")
        self.assertAlmostEqual(line.wms_surplus_value, 500000.0, places=2)
        self.assertAlmostEqual(line.wms_surplus_overrun_pallets, 500.0, places=2)
        self.assertAlmostEqual(line.wms_surplus_rate, RISK_RATE, places=4)

    def test_risk_ovr_is_billed_at_the_contract_rate_not_the_grid(self):
        """Décision du 17 octobre 2026 : un taux de la grille différent du
        taux négocié du contrat ne change pas RISK-OVR."""
        self.contract.wms_risk_coverage_rate = 0.25
        self._forfait_tariff()
        self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "insurance",
                "rate_insurance": RISK_RATE,
            }
        ).action_validate()
        self._overrun_insurance_line()
        self._reference_series()

        line = self._coverage_line(self._generate())

        # (500 / 1 000) × 1 000 000 DH × 0,25 % = 1 250,00 DH.
        self.assertAlmostEqual(line.quantity, 1250.00, places=2)
        self.assertAlmostEqual(line.wms_surplus_rate, 0.25, places=4)

    def test_real_value_declared_upfront_replaces_the_estimate(self):
        """INV-114 — réelle XOR estimée, jamais les deux."""
        self._forfait_tariff()
        self._overrun_insurance_line()
        # 400 000 DH déclarés sur les 500 palettes en surplus : la valeur du
        # surplus est communiquée, l'estimation au prorata n'a plus lieu.
        self._reference_series(surplus_value=400000.0)

        line = self._coverage_line(self._generate())

        self.assertEqual(line.wms_surplus_basis, "real")
        self.assertAlmostEqual(line.wms_surplus_value, 400000.0, places=2)
        self.assertAlmostEqual(line.quantity, 680.00, places=2)
        # Le défaut barré : 850 (estimée) + 680 (réelle) = 1 530.
        self.assertNotAlmostEqual(line.quantity, 1530.00, places=2)

    def test_retained_volume_is_task_057_sustained_never_the_peak(self):
        """UAT-06 — le volume est celui de TASK-057, aucun recalcul divergent."""
        self._forfait_tariff()
        self._overrun_insurance_line()
        # Un pic à 900 sur une heure, puis un dépassement soutenu de 500 :
        # la couverture doit assurer 500, jamais 900.
        self._full_series(
            datetime.datetime(2026, 5, 1),
            [900] + [OVERRUN_PALLETS] * 59 + [0] * 12,
            threshold=CONTRACTUAL_PALLETS,
        )

        line = self._coverage_line(self._generate())
        episode = self.Episode.search([("contract_id", "=", self.contract.id)])

        self.assertEqual(episode.peak_overrun, 900)
        self.assertEqual(episode.sustained_overrun, OVERRUN_PALLETS)
        self.assertAlmostEqual(
            line.wms_surplus_overrun_pallets, float(OVERRUN_PALLETS), places=2
        )
        self.assertAlmostEqual(line.quantity, EXPECTED_COVERAGE, places=2)

    def test_several_episodes_in_the_month_are_not_double_counted(self):
        """Le volume du mois est le maximum, jamais la somme (INV-039)."""
        self._forfait_tariff()
        self._overrun_insurance_line()
        # Deux épisodes facturables du même mois : 500 puis 300.
        self._full_series(
            datetime.datetime(2026, 5, 1),
            [OVERRUN_PALLETS] * 60 + [0] * 12 + [300] * 60 + [0] * 12,
            threshold=CONTRACTUAL_PALLETS,
        )

        line = self._coverage_line(
            self._generate(
                period_start=datetime.date(2026, 5, 1),
                period_end=datetime.date(2026, 5, 6),
            )
        )

        self.assertEqual(
            len(self.Episode.search([("contract_id", "=", self.contract.id)])), 2
        )
        # 500, pas 800 : couvrir la somme assurerait deux fois un surplus
        # dont une seule occurrence est facturée.
        self.assertAlmostEqual(line.wms_surplus_overrun_pallets, 500.0, places=2)
        self.assertAlmostEqual(line.quantity, EXPECTED_COVERAGE, places=2)


@tagged("post_install", "-at_install")
class TestWmsOverrunInsuranceStructure(TestWmsOverrunInsuranceBase):
    """INV-116 — un poste distinct de RISK, en rubrique B, qui se répète."""

    def test_coverage_line_is_rubric_b_and_distinct_from_risk(self):
        self._forfait_tariff()
        self._overrun_insurance_line()
        self._reference_series()

        line = self._coverage_line(self._generate())

        self.assertEqual(line.wms_billing_code, "RISK-OVR")
        self.assertNotEqual(line.wms_billing_code, "RISK")
        self.assertEqual(line.wms_invoice_rubric, "B")
        self.assertEqual(line.wms_contract_origin_id, self.contract)

    def test_coverage_follows_the_episode_not_a_once_per_lifetime_rule(self):
        """INV-116 — deux épisodes, deux mois de facturation, deux postes."""
        self._forfait_tariff()
        self._overrun_insurance_line()
        # Deux épisodes séparés, chacun devenant facturable dans sa propre
        # période : 05-01→05-03 puis 05-04→05-07.
        self._full_series(
            datetime.datetime(2026, 5, 1),
            [OVERRUN_PALLETS] * 60 + [0] * 12 + [OVERRUN_PALLETS] * 60 + [0] * 36,
            threshold=CONTRACTUAL_PALLETS,
        )

        first = self._coverage_line(
            self._generate(
                period_start=datetime.date(2026, 5, 1),
                period_end=datetime.date(2026, 5, 3),
            )
        )
        second = self._coverage_line(
            self._generate(
                period_start=datetime.date(2026, 5, 4),
                period_end=datetime.date(2026, 5, 7),
            )
        )

        self.assertAlmostEqual(first.quantity, EXPECTED_COVERAGE, places=2)
        self.assertAlmostEqual(second.quantity, EXPECTED_COVERAGE, places=2)
        self.assertNotEqual(first, second)

    def test_ordinary_risk_coverage_is_untouched_by_this_poste(self):
        """UAT-04 en non-régression : RISK n'est pas contaminé."""
        self._forfait_tariff()
        self._overrun_insurance_line()
        pallets = self._create_evidence_pallets(2, 10000.0, "RISK-UAT04")
        self._reference_series()

        move = self._generate()

        self.assertTrue(self._coverage_line(move))
        # Aucune palette n'a été marquée « couverture facturée » par RISK-OVR :
        # ce poste ne touche pas au drapeau à sens unique de RISK (INV-029).
        self.assertFalse(any(pallets.mapped("risk_coverage_invoiced")))
        self.assertFalse(
            self.env["wms.pallet"]
            .sudo()
            .search_count(
                [
                    ("risk_coverage_invoice_line_id", "in", move.invoice_line_ids.ids),
                ]
            )
        )


@tagged("post_install", "-at_install")
class TestWmsOverrunInsuranceEdgeCases(TestWmsOverrunInsuranceBase):
    """Dépassement nul, référentiel absent, contrat non forfaitaire."""

    def test_zero_overrun_produces_no_line_at_all(self):
        self._forfait_tariff()
        self._overrun_insurance_line()
        self._full_series(
            datetime.datetime(2026, 5, 1), [0] * 72, threshold=CONTRACTUAL_PALLETS
        )

        move = self._generate()

        # Pas une ligne à zéro : pas de fait générateur, pas de ligne. La
        # relaxation des services accessoires (INV-111) ne s'étend pas à ce poste.
        self.assertFalse(move)

    def test_zero_contractual_declared_value_is_reported_not_silent(self):
        self._forfait_tariff(declared_value=0.0)
        self._overrun_insurance_line()
        self._reference_series()

        with self.assertLogs("odoo.addons.wms_3pl_billing", level="WARNING") as logs:
            move = self._generate()

        self.assertFalse(move)
        self.assertTrue(
            any("valeur déclarée" in message for message in logs.output),
            logs.output,
        )

    def test_zero_contractual_pallets_avoids_division_by_zero(self):
        # La validation refuse désormais un seuil nul : seule une version
        # validée avant cette règle peut encore le porter.
        tariff = self._forfait_tariff()
        self.env.cr.execute(
            "UPDATE wms_tariff_config SET forfait_threshold = 0 WHERE id = %s",
            (tariff.id,),
        )
        tariff.invalidate_recordset(["forfait_threshold"])
        self._overrun_insurance_line()
        # Seuil nul : tout le stock est en dépassement, mais le dénominateur
        # du prorata est nul — la couverture ne peut pas estimer.
        self._reference_series()

        with self.assertLogs("odoo.addons.wms_3pl_billing", level="WARNING"):
            move = self._generate()

        self.assertFalse(move)

    def test_no_forfait_tariff_means_the_poste_does_not_exist(self):
        """Contrat non forfaitaire : aucun référentiel, donc aucun poste."""
        self._overrun_insurance_line()
        self._reference_series()

        self.assertFalse(self._generate())

    def test_negative_contractual_declared_value_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._forfait_tariff(declared_value=-1.0)

    def _amount_for_frozen_episode(self, surplus_value):
        """RISK-OVR d'un épisode figé portant ``surplus_value``, et sa base."""
        tariff = self._forfait_tariff()
        line = self._overrun_insurance_line()
        episode = self.Episode.new(
            {
                "sustained_overrun": OVERRUN_PALLETS,
                "surplus_declared_value": surplus_value,
                "currency_id": self.contract.currency_id.id,
            }
        )
        amount = line._wms_overrun_insurance_amount(
            tariff,
            OVERRUN_PALLETS,
            episode,
            datetime.date(2026, 5, 1),
            datetime.date(2026, 5, 31),
        )
        return amount, line._wms_pop_overrun_insurance_basis()

    def test_frozen_negative_episode_uses_the_contractual_estimate(self):
        """Un épisode figé avant le plancher avec une valeur négative n'est
        pas une valeur communiquée : la couverture estime, comme pour zéro."""
        with self.assertLogs(
            "odoo.addons.wms_3pl_billing.models.contract_line", level="WARNING"
        ):
            amount, basis = self._amount_for_frozen_episode(-4000.0)
        self.assertAlmostEqual(amount, EXPECTED_COVERAGE, places=2)
        self.assertEqual(basis["wms_surplus_basis"], "estimated")
        self.assertAlmostEqual(basis["wms_surplus_value"], 500000.0, places=2)

    def test_zero_frozen_episode_still_uses_the_estimate(self):
        amount, basis = self._amount_for_frozen_episode(0.0)
        self.assertAlmostEqual(amount, EXPECTED_COVERAGE, places=2)
        self.assertEqual(basis["wms_surplus_basis"], "estimated")

    def test_positive_frozen_episode_keeps_the_real_value(self):
        amount, basis = self._amount_for_frozen_episode(400000.0)
        self.assertAlmostEqual(amount, 680.00, places=2)
        self.assertEqual(basis["wms_surplus_basis"], "real")
        self.assertAlmostEqual(basis["wms_surplus_value"], 400000.0, places=2)


@tagged("post_install", "-at_install")
class TestWmsOverrunInsuranceRegularisation(TestWmsOverrunInsuranceBase):
    """FLOW-079, INV-115 — la régularisation émet l'écart, jamais le total."""

    def setUp(self):
        super().setUp()
        self._forfait_tariff()
        self._overrun_insurance_line()
        self._reference_series()
        self.origin_move = self._generate()
        self.origin = self._coverage_line(self.origin_move)
        self.assertAlmostEqual(self.origin.quantity, EXPECTED_COVERAGE, places=2)

    def _regularise(self, real_value):
        self.origin.write({"wms_surplus_real_value": real_value})
        action = self.origin.action_wms_regularise_overrun_insurance()
        return self.env["account.move"].browse(action["res_id"])

    def test_flow_079_downward_emits_a_170_dh_credit_note(self):
        """850 DH émis sur 500 000 estimés, 400 000 réels → avoir de 170 DH."""
        move = self._regularise(400000.0)
        line = move.invoice_line_ids

        self.assertEqual(move.move_type, "out_refund")
        self.assertEqual(len(line), 1)
        self.assertAlmostEqual(line.price_subtotal, 170.00, places=2)
        self.assertAlmostEqual(line.wms_regularisation_delta, -170.00, places=2)
        self.assertEqual(line.wms_regularisation_origin_id, self.origin)
        # Le cumul de la période : 680 DH — soit 400 000 × 0,17 %.
        self.assertAlmostEqual(self.origin.wms_surplus_total_billed, 680.00, places=2)
        # Le défaut à éviter : 850 + 680 = 1 530.
        self.assertNotAlmostEqual(
            self.origin.wms_surplus_total_billed, 1530.00, places=2
        )

    def test_upward_emits_a_complementary_invoice_of_the_gap_only(self):
        """600 000 réels → dû 1 020, déjà 850 → complément de 170 DH."""
        move = self._regularise(600000.0)
        line = move.invoice_line_ids

        self.assertEqual(move.move_type, "out_invoice")
        self.assertAlmostEqual(line.price_subtotal, 170.00, places=2)
        self.assertAlmostEqual(line.wms_regularisation_delta, 170.00, places=2)
        self.assertAlmostEqual(self.origin.wms_surplus_total_billed, 1020.00, places=2)

    def _approval_users(self):
        """Comptable, Resp. Admin et DG : tous administrateurs comptables."""
        return tuple(
            new_test_user(
                self.env,
                login="wms_regularisation_%s" % name,
                groups="base.group_user,account.group_account_manager" + extra,
                company_id=self.env.company.id,
            )
            for name, extra in (
                ("accountant", ""),
                ("resp_admin", ",wms_security.group_finance"),
                ("dg", ",wms_3pl_billing.group_dg"),
            )
        )

    def _assert_regularisation_goes_through_the_approval(self, real_value, move_type):
        """La pièce de régularisation reste un brouillon non approuvé ; aucun
        chemin ne la comptabilise avant la vérification du Resp. Admin puis
        la confirmation DG, qui la comptabilise comme une facture de fin de
        mois."""
        accountant, resp_admin, dg = self._approval_users()
        origin = self.origin.with_user(resp_admin)
        origin.write({"wms_surplus_real_value": real_value})
        action = origin.action_wms_regularise_overrun_insurance()
        move = self.env["account.move"].browse(action["res_id"])
        self.assertEqual(move.move_type, move_type)
        self.assertEqual(move.invoice_line_ids.wms_regularisation_origin_id, self.origin)
        self.assertEqual((move.state, move.x_wms_validation_state), ("draft", "draft"))
        self.assertTrue(move.x_wms_needs_approval, "the approval buttons show")
        for post in (
            lambda m: m.action_post(),
            lambda m: m._post(soft=False),
            lambda m: m.write({"state": "posted"}),
        ):
            with self.assertRaisesRegex(UserError, "cannot be posted"):
                post(move.with_user(accountant))
        self.assertEqual(move.state, "draft")

        move.with_user(resp_admin).action_wms_invoice_validate()
        self.assertEqual((move.state, move.x_wms_validation_state), ("draft", "validated"))
        with self.assertRaisesRegex(UserError, "cannot be posted"):
            move.with_user(resp_admin).action_post()
        with self.assertRaisesRegex(UserError, "DG"):
            move.with_user(resp_admin).action_wms_invoice_confirm()

        move.with_user(dg).action_wms_invoice_confirm()
        self.assertEqual((move.state, move.x_wms_validation_state), ("posted", "invoiced"))
        return move

    def test_a_regularisation_invoice_is_posted_only_through_the_approval(self):
        """600 000 réels : le complément de 170 DH attend l'approbation."""
        move = self._assert_regularisation_goes_through_the_approval(
            600000.0, "out_invoice"
        )
        self.assertAlmostEqual(move.amount_untaxed, 170.00, places=2)

    def test_a_regularisation_credit_note_is_posted_only_through_the_approval(self):
        """400 000 réels : l'avoir de 170 DH attend l'approbation."""
        move = self._assert_regularisation_goes_through_the_approval(
            400000.0, "out_refund"
        )
        self.assertAlmostEqual(move.amount_untaxed, 170.00, places=2)
        self.assertAlmostEqual(self.origin.wms_surplus_total_billed, 680.00, places=2)

    def test_only_the_dg_resets_an_approved_regularisation_credit_note(self):
        """L'avoir de régularisation n'extourne aucune facture : comptabilisé,
        il n'entre pas dans l'arbre d'une facture 3PL et reste remis en
        brouillon. Il porte la confirmation du DG : seul le DG le remet en
        brouillon, et il repasse alors par la vérification et l'approbation."""
        move = self._assert_regularisation_goes_through_the_approval(
            400000.0, "out_refund"
        )
        # Les utilisateurs que l'approbation vient de créer.
        Users = self.env["res.users"]
        accountant, resp_admin, dg = (
            Users.search([("login", "=", "wms_regularisation_%s" % name)])
            for name in ("accountant", "resp_admin", "dg")
        )
        self.assertFalse(move.reversed_entry_id)
        for user in (accountant, resp_admin):
            with self.assertRaisesRegex(UserError, "Billing DG"):
                move.with_user(user).button_draft()
            self.assertEqual(
                (move.state, move.x_wms_validation_state), ("posted", "invoiced")
            )

        move.with_user(dg).button_draft()

        self.assertEqual((move.state, move.x_wms_validation_state), ("draft", "draft"))

    def test_the_upgrade_flags_a_regularisation_draft_left_unflagged(self):
        """Un brouillon créé avant la mise à jour attend lui aussi l'approbation."""
        move = self._regularise(600000.0)
        self.assertEqual(move.state, "draft")
        # Le drapeau tel que l'écrivait le code d'avant.
        self.env.cr.execute(
            "UPDATE account_move SET x_wms_needs_approval = FALSE WHERE id = %s",
            [move.id],
        )
        move.invalidate_recordset(["x_wms_needs_approval"])

        self._run_post_migrate_3_4()

        move.invalidate_recordset(["x_wms_needs_approval"])
        self.assertTrue(move.x_wms_needs_approval)
        with self.assertRaisesRegex(UserError, "cannot be posted"):
            move.action_post()

    def test_the_upgrade_flags_a_posted_regularisation_as_confirmed(self):
        """Comptabilisée selon la règle d'alors : notée confirmée, sa remise
        en brouillon la ramène sous l'approbation."""
        move = self._assert_regularisation_goes_through_the_approval(
            600000.0, "out_invoice"
        )
        self.assertEqual(move.state, "posted")
        # Comptabilisée directement, comme le permettait le code d'avant.
        self.env.cr.execute(
            "UPDATE account_move SET x_wms_needs_approval = FALSE, "
            "x_wms_validation_state = 'draft' WHERE id = %s",
            [move.id],
        )
        move.invalidate_recordset(["x_wms_needs_approval", "x_wms_validation_state"])

        self._run_post_migrate_3_4()

        move.invalidate_recordset(["x_wms_needs_approval", "x_wms_validation_state"])
        self.assertTrue(move.x_wms_needs_approval)
        self.assertEqual(move.x_wms_validation_state, "invoiced")

    def _run_post_migrate_3_4(self):
        path = pathlib.Path(__file__).parents[1] / "migrations/20.0.3.4.0/post-migrate.py"
        spec = importlib.util.spec_from_file_location("wms_3pl_billing_pm_3_4", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        script.migrate(self.env.cr, "20.0.3.3.0")

    def test_regularisation_keeps_the_taxes_and_fiscal_position_of_its_origin(self):
        """L'écart corrige la ligne d'origine : il en reprend les taxes et la
        position fiscale, même si celle du client a changé depuis."""
        later_position = self.env["account.fiscal.position"].create(
            {"name": "Position postérieure", "company_id": self.origin.company_id.id}
        )
        self.owner.with_company(
            self.origin.company_id
        ).property_account_position_id = later_position

        move = self._regularise(400000.0)

        self.assertEqual(move.fiscal_position_id, self.origin_move.fiscal_position_id)
        self.assertEqual(move.invoice_line_ids.tax_ids, self.origin.tax_ids)

    def test_successive_regularisations_never_re_emit_the_full_amount(self):
        """Le second écart part du cumul, pas du montant d'origine."""
        self._regularise(400000.0)
        self.assertAlmostEqual(self.origin.wms_surplus_total_billed, 680.00, places=2)

        second = self._regularise(500000.0)

        self.assertEqual(second.move_type, "out_invoice")
        self.assertAlmostEqual(second.invoice_line_ids.price_subtotal, 170.00, places=2)
        # Retour exact à 850 : la valeur réelle vaut à nouveau l'estimation.
        self.assertAlmostEqual(self.origin.wms_surplus_total_billed, 850.00, places=2)
        self.assertEqual(len(self.origin.wms_regularisation_line_ids), 2)

    def test_regularisation_without_a_gap_is_refused(self):
        with self.assertRaises(UserError):
            self._regularise(500000.0)

    def test_regularisation_requires_a_declared_real_value(self):
        with self.assertRaises(UserError):
            self.origin.action_wms_regularise_overrun_insurance()

    def _finance_user(self):
        return new_test_user(
            self.env,
            login="wms_overrun_finance",
            groups="base.group_user,account.group_account_manager,"
            "wms_security.group_finance",
            company_id=self.env.company.id,
        )

    def test_negative_real_value_is_refused(self):
        """-400 000 declared gave a credit note of 1 530 and a net RISK-OVR
        of -680: a negative insured value is never accepted."""
        origin = self.origin.with_user(self._finance_user())
        with self.assertRaisesRegex(ValidationError, "cannot be negative"):
            origin.write({"wms_surplus_real_value": -400000.0})
        self.assertEqual(self.origin.wms_surplus_real_value, 0.0)
        self.assertFalse(self.origin.wms_regularisation_line_ids)

    def test_negative_real_value_stored_before_the_check_is_not_regularised(self):
        self.env.cr.execute(
            "UPDATE account_move_line SET wms_surplus_real_value = -400000 "
            "WHERE id = %s",
            (self.origin.id,),
        )
        self.origin.invalidate_recordset(["wms_surplus_real_value"])
        with self.assertRaisesRegex(UserError, "cannot be negative"):
            self.origin.action_wms_regularise_overrun_insurance()
        self.assertFalse(self.origin.wms_regularisation_line_ids)

    def test_zero_and_positive_real_values_work_as_before(self):
        origin = self.origin.with_user(self._finance_user())
        origin.write({"wms_surplus_real_value": 0.0})
        with self.assertRaisesRegex(UserError, "rien à régulariser"):
            origin.action_wms_regularise_overrun_insurance()
        origin.write({"wms_surplus_real_value": 400000.0})
        action = origin.action_wms_regularise_overrun_insurance()
        move = self.env["account.move"].browse(action["res_id"])
        self.assertEqual(move.move_type, "out_refund")
        self.assertAlmostEqual(move.amount_untaxed, 170.00, places=2)
        self.assertAlmostEqual(self.origin.wms_surplus_total_billed, 680.00, places=2)

    def test_regularisation_on_a_closed_fiscal_year_is_refused(self):
        self.origin.company_id.sudo().write(
            {"fiscalyear_lock_date": datetime.date(2026, 12, 31)}
        )
        self.origin.write({"wms_surplus_real_value": 400000.0})

        with self.assertRaises(UserError):
            self.origin.action_wms_regularise_overrun_insurance()

    def test_a_regularisation_line_cannot_itself_be_regularised(self):
        reg_line = self._regularise(400000.0).invoice_line_ids
        reg_line.write({"wms_surplus_real_value": 300000.0})

        with self.assertRaises(UserError):
            reg_line.action_wms_regularise_overrun_insurance()

    def test_a_line_without_a_frozen_basis_is_not_regularisable(self):
        # The basis is frozen evidence: only a privileged write removes it.
        self.origin.sudo().write({"wms_surplus_basis": False})

        with self.assertRaises(UserError):
            self.origin._wms_assert_regularisable_surplus_line()

    def test_declared_value_entry_is_restricted(self):
        """La valeur déclarée d'un client est une donnée restreinte."""
        plain_user = self.env["res.users"].create(
            {
                "name": "Sans droit facturation",
                "login": "wms_task077_no_rights",
                "group_ids": [(6, 0, [self.env.ref("base.group_user").id])],
            }
        )
        with self.assertRaises(UserError):
            self.origin.with_user(
                plain_user
            )._wms_assert_surplus_declaration_rights()

    def test_regularisation_is_linked_to_its_origin_period(self):
        move = self._regularise(400000.0)
        line = move.invoice_line_ids

        # La pièce ne porte pas d'identité de période 3PL — elle entrerait en
        # collision avec la facture qu'elle corrige. Le rattachement passe
        # par la ligne d'origine, qui porte la période.
        self.assertFalse(move.x_wms_contract_id)
        self.assertEqual(
            line.wms_regularisation_origin_id.wms_period_start,
            datetime.date(2026, 5, 1),
        )
        self.assertEqual(
            line.wms_regularisation_origin_id.wms_period_end,
            datetime.date(2026, 5, 3),
        )
        self.assertIn("régularisation", line.name)

    def test_frozen_basis_survives_a_later_tariff_change(self):
        """Un référentiel modifié après coup ne réécrit pas l'écart."""
        tariff = self.env["wms.tariff.config"].search(
            [("contract_id", "=", self.contract.id), ("tariff_model", "=", "forfait")]
        )
        # Une version validée ne se modifie plus : le changement est une
        # nouvelle version.
        version = tariff.browse(tariff.action_new_version()["res_id"])
        version.write({"forfait_declared_value": 2000000.0})
        version.action_validate()
        self.contract.write({"wms_risk_coverage_rate": 1.0})

        move = self._regularise(400000.0)

        # L'écart reste calculé au taux de 0,17 % figé à l'émission.
        self.assertAlmostEqual(
            move.invoice_line_ids.wms_regularisation_delta, -170.00, places=2
        )
        self.assertAlmostEqual(self.origin.wms_surplus_rate, RISK_RATE, places=4)


@tagged("post_install", "-at_install")
class TestWmsOverrunInsuranceNonRegression(TestWmsOverrunInsuranceBase):
    """Les autres postes ne bougent pas d'un centime."""

    def test_forfait_and_overrun_amounts_are_unchanged(self):
        """STO forfaitaire et dépassement : mêmes montants qu'avant RISK-OVR."""
        self._forfait_tariff()
        forfait_line = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        self._overrun_insurance_line()
        self._reference_series()

        move = self._generate()
        forfait_lines = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == forfait_line
        )
        portion = {line.wms_forfait_portion: line for line in forfait_lines}

        self.assertEqual(set(portion), {"forfait", "overrun"})
        self.assertEqual(
            (portion["forfait"].quantity, portion["forfait"].price_unit), (1.0, 5000.0)
        )
        # 500 palettes × 220 DH — RISK-OVR ne touche pas au dépassement.
        self.assertAlmostEqual(portion["overrun"].quantity, 110000.0, places=2)
        self.assertEqual(portion["forfait"].wms_invoice_rubric, "A")
        self.assertEqual(portion["overrun"].wms_invoice_rubric, "B")
        # Et la couverture RISK-OVR s'ajoute en rubrique B, sans les altérer.
        self.assertAlmostEqual(
            self._coverage_line(move).quantity, EXPECTED_COVERAGE, places=2
        )

    def test_the_overrun_episode_is_billed_by_the_forfait_line_only(self):
        """INV-040 — l'épisode vise la ligne du forfait, jamais celle de RISK-OVR."""
        self._forfait_tariff()
        forfait_line = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        self._overrun_insurance_line()
        self._reference_series()

        move = self._generate()
        episode = self.Episode.search([("contract_id", "=", self.contract.id)])

        self.assertTrue(episode.billed)
        self.assertEqual(episode.invoice_line_id.contract_line_id, forfait_line)
        self.assertEqual(episode.invoice_line_id.wms_forfait_portion, "overrun")
        self.assertNotEqual(
            episode.invoice_line_id, self._coverage_line(move)
        )

    def test_no_pending_basis_leaks_when_the_line_is_not_emitted(self):
        """Rien ne reste dans le canal de mémorisation si rien n'est facturé."""
        self._forfait_tariff()
        line = self._overrun_insurance_line()
        self._full_series(
            datetime.datetime(2026, 5, 1), [0] * 72, threshold=CONTRACTUAL_PALLETS
        )

        self._generate()

        self.assertFalse(line._wms_pop_overrun_insurance_basis())
