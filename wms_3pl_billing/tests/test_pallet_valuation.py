# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-055 — Mode de valorisation Poids/Valeur déclarée et couverture du
risque unique, facturée une seule fois.

Ordre délibéré : le test d'étanchéité comptable (INV-032, FLOW-022) est le
premier de ce fichier, conformément au ``test_strategy`` de la tâche
(« Test d'étanchéité comptable écrit en premier »). Tout le reste suit les
Verifiable Flow Goals et le Domain / State Invariants de TASK-055.
"""
import datetime
from unittest.mock import patch

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.product.models.product_template import ProductTemplate

from .common_received_pallets import create_received_pallets


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe (voir les autres
    suites du module pour la même garde)."""
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(
        "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
    )
    return {"wms_zone_category_id": category.id} if category else {}


def _backfill_category_on_create(original_create):
    """Voir test_invoice_generation.py — même garde pour les produits que
    ``AccountTestInvoicingCommon.setUpClass()`` crée avant que ce fichier
    n'ait la main."""

    def _create(self, vals_list):
        if "wms_zone_category_id" in self._fields:
            category = self.env.ref(
                "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
            )
            if category:
                items = [vals_list] if isinstance(vals_list, dict) else vals_list
                for vals in items:
                    vals.setdefault("wms_zone_category_id", category.id)
        return original_create(self, vals_list)

    return _create


@tagged("post_install", "-at_install")
class TestWmsPalletValuationBase(AccountTestInvoicingCommon):
    """Fixtures communes : owner, produit, dimension, contrat validé.

    Hérite de ``AccountTestInvoicingCommon`` (comme test_invoice_generation.py)
    plutôt que ``TransactionCase`` : plusieurs tests de ce fichier déclenchent
    la création réelle d'une facture (``_generate_invoice_draft``), qui exige
    un plan comptable et des comptes de revenu déjà en place.
    """

    @classmethod
    def _wms_disable_tier_validation(cls):
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def setUpClass(cls):
        with patch.object(
            ProductTemplate,
            "create",
            _backfill_category_on_create(ProductTemplate.create),
        ):
            super().setUpClass()
        cls._wms_disable_tier_validation()
        # Le taux société des calculs de ce fichier, posé ici : le module n'en
        # livre aucun par défaut. Les tests qui le changent le remettent à
        # cette valeur.
        cls.env.company.wms_taux_assurance = 0.17
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Valorisation"}
        )
        category_vals = {"name": "PEC valorisation"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_VAL"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Viande valorisée",
                "type": "consu",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        # product_a (AccountTestInvoicingCommon) porte déjà un compte de
        # revenu et des taxes de vente — exactement ce dont
        # _generate_invoice_draft a besoin pour créer une facture réelle.
        cls.billing_product = cls.product_a

        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Contrat valorisation",
                "partner_id": cls.owner.id,
                "company_id": cls.env.company.id,
                # Le taux facturé est celui du contrat, plus celui de la grille.
                "wms_risk_coverage_rate": 0.17,
            }
        )
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.contract.action_wms_validate()

    def _tariff(self, model="insurance", **kwargs):
        vals = {"contract_id": self.contract.id, "tariff_model": model}
        vals.update(kwargs)
        tariff = self.env["wms.tariff.config"].create(vals)
        tariff.action_validate()
        return tariff

    def _insurance_line(self, contract=None, date_start=None):
        return self.env["contract.line"].create(
            {
                "contract_id": (contract or self.contract).id,
                "product_id": self.billing_product.id,
                "name": "Couverture du risque",
                "qty_type": "wms_insurance",
                "quantity": 1.0,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": date_start or datetime.date(2026, 1, 1),
            }
        )

    def _pallet_vals(self, owner=None, reception_datetime=None, **overrides):
        vals = {
            "owner_id": (owner or self.owner).id,
            "product_id": self.product.id,
            "sanitary_category_id": self.category.id,
            "carton_qty": 1,
            "dimension_id": self.dimension.id,
            "reception_datetime": reception_datetime
            or datetime.datetime(2026, 1, 10, 8, 0, 0),
        }
        vals.update(overrides)
        return vals

    def _pallet(self, owner=None, reception_datetime=None, **overrides):
        return self.env["wms.pallet"].create(
            self._pallet_vals(owner, reception_datetime, **overrides)
        )

    def _received_pallet(self, owner=None, reception_datetime=None, **overrides):
        """La même palette, reçue : rangée, donc couverte (une palette en
        brouillon ne se facture pas)."""
        return create_received_pallets(
            self.env["wms.pallet"],
            [self._pallet_vals(owner, reception_datetime, **overrides)],
        )

    def _pallet_as(self, user, **overrides):
        """La même palette, créée sous l'identité d'un utilisateur donné."""
        return (
            self.env["wms.pallet"]
            .with_user(user)
            .create(self._pallet_vals(**overrides))
        )

    def _invoice_risk_pallet(self, pallet=None):
        self._tariff("insurance", rate_insurance=0.17)
        contract_line = self._insurance_line(
            date_start=datetime.date(2026, 1, 1)
        )
        pallet = pallet or self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31)
        )
        linked_line = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == contract_line
        )
        pallet.invalidate_recordset()
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, linked_line)
        return pallet, move, linked_line


class TestWmsPalletAccountingIsolation(TestWmsPalletValuationBase):
    """INV-032 / FLOW-022 — la valeur déclarée n'entre JAMAIS en comptabilité.

    Écrit en premier (rouge), avant toute implémentation, conformément au
    test_strategy explicite de TASK-055 : c'est le point le plus critique de
    la recette comptable.
    """

    def test_pallet_valuation_never_touches_stock_accounting(self):
        standard_price_before = self.product.standard_price
        move_count_before = self.env["stock.move"].search_count(
            [("product_id", "=", self.product.id)]
        )
        aml_count_before = self.env["account.move.line"].search_count(
            [("product_id", "=", self.product.id)]
        )

        pallet = self._pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
        )
        # Touch every valuation field, including a mode switch, exactly the
        # sequence a receptionist would perform.
        pallet.valuation_mode = "declared_value"
        pallet.declared_value = 12345.0
        pallet.valuation_mode = "weight"
        pallet.unit_price_kg = 71.0

        self.product.invalidate_recordset()
        self.assertEqual(
            self.product.standard_price,
            standard_price_before,
            "La valeur déclarée d'une palette ne doit jamais modifier le "
            "standard_price du produit (INV-032, INV-075).",
        )
        self.assertEqual(
            self.env["stock.move"].search_count(
                [("product_id", "=", self.product.id)]
            ),
            move_count_before,
            "Aucun stock.move ne doit naître d'une écriture de valorisation "
            "de palette : ce n'est pas un mouvement de stock.",
        )
        self.assertEqual(
            self.env["account.move.line"].search_count(
                [("product_id", "=", self.product.id)]
            ),
            aml_count_before,
            "Aucune écriture comptable ne doit naître d'une écriture de "
            "valorisation de palette hors de la ligne de facture explicite "
            "de couverture du risque (INV-032).",
        )

    def test_risk_coverage_invoice_line_is_the_only_accounting_trace(self):
        """Après facturation de la couverture, la seule trace comptable est
        la ligne de facture explicite — jamais une écriture de stock."""
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )

        move_count_before = self.env["stock.move"].search_count(
            [("product_id", "=", self.product.id)]
        )

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract,
            datetime.date(2026, 1, 1),
            datetime.date(2026, 1, 31),
        )

        self.assertTrue(move, "La facture de couverture doit être créée")
        self.assertEqual(
            self.env["stock.move"].search_count(
                [("product_id", "=", self.product.id)]
            ),
            move_count_before,
            "Facturer la couverture du risque ne doit créer aucun "
            "stock.move.",
        )


@tagged("post_install", "-at_install")
class TestWmsPalletValuationCalc(TestWmsPalletValuationBase):
    """FLOW-019, FLOW-021, INV-030, INV-031 — calcul de valorisation."""

    def test_weight_mode_worked_example_800kg_70dh(self):
        """Exemple : 800 kg × 70 DH/kg = 56 000 DH, couverture 0,17 % = 95,20 DH."""
        self._tariff("insurance", rate_insurance=0.17)
        pallet = self._pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        self.assertAlmostEqual(pallet.declared_value, 56000.0, places=2)
        self.assertAlmostEqual(pallet.risk_coverage_amount, 95.20, places=2)

    def test_unit_price_kg_keeps_its_sub_cent_precision(self):
        """Un P.U./kg de 0,125 reste 0,125 en base : arrondi au centime comme
        un montant, il valoriserait 1 000 kg à 130 au lieu de 125. Seule la
        valeur déclarée, un montant, s'arrondit au centime."""
        pallet = self._pallet(
            valuation_mode="weight", weight=1000.0, unit_price_kg=0.125
        )
        pallet.flush_recordset()
        self.env.cr.execute(
            "SELECT unit_price_kg FROM wms_pallet WHERE id = %s", [pallet.id]
        )
        self.assertEqual(float(self.env.cr.fetchone()[0]), 0.125)
        pallet.invalidate_recordset()
        self.assertEqual(pallet.unit_price_kg, 0.125)
        self.assertEqual(pallet.declared_value, 125.0)

    def test_weight_mode_missing_weight_raises_explicit_error(self):
        """Poids manquant en mode weight → erreur explicite à la facturation,
        jamais une valorisation à zéro silencieuse (FLOW-019, edge case)."""
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        self._received_pallet(
            valuation_mode="weight",
            weight=0.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )
        with self.assertRaises(UserError):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract,
                datetime.date(2026, 1, 1),
                datetime.date(2026, 1, 31),
            )

    def test_weight_mode_missing_unit_price_raises_explicit_error(self):
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=0.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )
        with self.assertRaises(UserError):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract,
                datetime.date(2026, 1, 1),
                datetime.date(2026, 1, 31),
            )

    def test_declared_value_mode_uses_entered_value_as_is(self):
        """INV-030 : en mode declared_value, la valeur saisie est utilisée
        telle quelle — aucun calcul par poids."""
        self._tariff("insurance", rate_insurance=0.17)
        pallet = self._pallet(
            valuation_mode="declared_value",
            weight=999.0,  # doit être ignoré dans ce mode
            unit_price_kg=999.0,
            declared_value=8000.0,
        )
        self.assertAlmostEqual(pallet.declared_value, 8000.0, places=2)
        self.assertAlmostEqual(pallet.risk_coverage_amount, 13.60, places=2)

    def test_pallet_born_with_a_declared_value_is_valued_by_it(self):
        """Une palette de listing arrive avec sa valeur déclarée, sans P.U./kg :
        elle naît en mode « Valeur déclarée » et sa couverture se facture."""
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        pallet = self._received_pallet(weight=420.0, declared_value=8000.0)
        self.assertEqual(pallet.valuation_mode, "declared_value")
        self.assertAlmostEqual(pallet.risk_coverage_amount, 13.60, places=2)
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract,
            datetime.date(2026, 1, 1),
            datetime.date(2026, 1, 31),
        )
        self.assertTrue(move, "la facture du contrat n'est plus refusée")

    def test_pallet_without_declared_value_keeps_weight_default(self):
        """Le mode « Poids » reste le mode par défaut."""
        self.assertEqual(self._pallet(weight=420.0).valuation_mode, "weight")
        pallet = self._pallet(
            weight=800.0, unit_price_kg=70.0, declared_value=1.0
        )
        self.assertEqual(pallet.valuation_mode, "weight")

    def test_negative_valuation_inputs_are_refused(self):
        """No input can make the insured value negative: neither the price per
        kilogram of the weight mode nor the value entered in declared-value
        mode, at creation or at write. Zero is kept."""
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._pallet(valuation_mode="weight", weight=800.0, unit_price_kg=-70.0)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._pallet(valuation_mode="declared_value", declared_value=-8000.0)
        pallet = self._pallet(valuation_mode="weight", weight=800.0, unit_price_kg=0.0)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            pallet.write({"unit_price_kg": -70.0})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            pallet.write({"valuation_mode": "declared_value", "declared_value": -1.0})
        self.assertEqual(pallet.declared_value, 0.0)
        self.assertEqual(pallet.risk_coverage_amount, 0.0)

    def test_stored_negative_declared_value_is_never_billed(self):
        """A pallet stored negative before the check is refused at billing,
        never billed a negative coverage."""
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        pallet = self._received_pallet(declared_value=8000.0)
        # A row written before the constraint existed: only SQL can make one.
        self.env.cr.execute(
            "UPDATE wms_pallet SET declared_value = -8000 WHERE id = %s", [pallet.id]
        )
        pallet.invalidate_recordset(["declared_value"])
        with self.assertRaisesRegex(UserError, "negative declared value"):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract,
                datetime.date(2026, 1, 1),
                datetime.date(2026, 1, 31),
            )

    def test_zero_declared_value_is_refused_at_billing(self):
        """FLOW-019, pas de valorisation à zéro silencieuse : une palette en
        valeur déclarée laissée à zéro bloque la facture de couverture au lieu
        d'y passer pour 0 et d'être marquée facturée."""
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        pallet = self._received_pallet(declared_value=8000.0)
        pallet.write({"valuation_mode": "declared_value", "declared_value": 0.0})
        with self.assertRaisesRegex(UserError, "zero declared value"):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract,
                datetime.date(2026, 1, 1),
                datetime.date(2026, 1, 31),
            )

    def test_switch_mode_before_invoicing_recomputes(self):
        """FLOW-021 : bascule de mode avant facturation, toujours possible."""
        self._tariff("insurance", rate_insurance=0.17)
        pallet = self._pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        self.assertAlmostEqual(pallet.declared_value, 56000.0, places=2)

        pallet.write({"valuation_mode": "declared_value", "declared_value": 8000.0})
        self.assertEqual(pallet.valuation_mode, "declared_value")
        self.assertAlmostEqual(pallet.declared_value, 8000.0, places=2)
        self.assertAlmostEqual(pallet.risk_coverage_amount, 13.60, places=2)

    def test_switch_mode_after_invoicing_is_refused(self):
        """FLOW-021 : bascule refusée une fois risk_coverage_invoiced=True."""
        pallet = self._received_pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        pallet, _move, _linked_line = self._invoice_risk_pallet(pallet)
        with self.assertRaises(UserError):
            pallet.write({"valuation_mode": "declared_value"})

    # Le taux de repli 0,17 % est la donnée du déploiement :
    # test_rate_resolution_default_017_percent est dans la recette du déploiement.

    def test_rate_resolution_company_fallback(self):
        """INV-031 : pas de tarif contrat → repli société (wms_taux_assurance)."""
        self.env.company.wms_taux_assurance = 1.0
        pallet = self._pallet(
            valuation_mode="declared_value", declared_value=10000.0
        )
        self.assertAlmostEqual(pallet.risk_coverage_amount, 100.0, places=2)
        self.env.company.wms_taux_assurance = 0.17

    def test_rate_resolution_contract_priority_over_company(self):
        """INV-031 : le taux du contrat du client prime sur la société."""
        self.env.company.wms_taux_assurance = 1.0
        self.contract.wms_risk_coverage_rate = 0.5
        self._tariff("insurance", rate_insurance=0.17)
        pallet = self._pallet(
            valuation_mode="declared_value", declared_value=10000.0
        )
        self.assertAlmostEqual(pallet.risk_coverage_amount, 50.0, places=2)
        self.env.company.wms_taux_assurance = 0.17

    def test_grid_versions_do_not_change_the_contract_rate(self):
        """Décision du 17 octobre 2026 : les versions datées de la grille ne
        sont que l'historique ; chaque palette se couvre au taux du contrat."""
        with freeze_time("2026-05-10 12:00:00"):
            first = self._tariff("insurance", rate_insurance=0.5)
        version = first.browse(first.action_new_version()["res_id"])
        version.rate_insurance = 1.0
        with freeze_time("2026-05-20 12:00:00"):
            version.action_validate()
        may = self._pallet(
            valuation_mode="declared_value",
            declared_value=10000.0,
            reception_datetime=datetime.datetime(2026, 5, 25, 8, 0, 0),
        )
        june = self._pallet(
            valuation_mode="declared_value",
            declared_value=10000.0,
            reception_datetime=datetime.datetime(2026, 6, 5, 8, 0, 0),
        )
        self.assertAlmostEqual(may.risk_coverage_amount, 17.0, places=2)
        self.assertAlmostEqual(june.risk_coverage_amount, 17.0, places=2)

    def test_rate_is_the_contract_covering_the_reception_date(self):
        """Deux contrats successifs du client : la palette reçue sous le
        second prend le taux du second, pas celui du contrat échu."""

        def dated_contract(name, start, end, rate):
            contract = self.env["contract.contract"].create(
                {
                    "name": name,
                    "partner_id": self.owner.id,
                    "company_id": self.env.company.id,
                    "wms_date_start": start,
                    "wms_date_end": end,
                    "wms_risk_coverage_rate": rate,
                }
            )
            contract.action_wms_validate()
            tariff = self.env["wms.tariff.config"].create(
                {
                    "contract_id": contract.id,
                    "tariff_model": "insurance",
                }
            )
            tariff.action_validate()
            return contract

        dated_contract(
            "Contrat 2026",
            datetime.date(2026, 1, 1),
            datetime.date(2026, 12, 31),
            0.17,
        )
        dated_contract("Contrat 2027", datetime.date(2027, 1, 1), False, 0.20)
        pallet = self._pallet(
            valuation_mode="declared_value",
            declared_value=100000.0,
            reception_datetime=datetime.datetime(2027, 2, 10, 8, 0, 0),
        )
        self.assertAlmostEqual(pallet.risk_coverage_amount, 200.0, places=2)

    def test_draft_insurance_tariff_is_ignored_until_validated(self):
        self.env.company.wms_taux_assurance = 1.0
        self.contract.wms_risk_coverage_rate = 0.5
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "insurance",
                "rate_insurance": 0.17,
            }
        )
        pallet = self._pallet(
            valuation_mode="declared_value", declared_value=10000.0
        )
        self.assertEqual(tariff.validation_state, "draft")
        self.assertAlmostEqual(pallet._wms_resolve_risk_coverage_rate(), 1.0)
        tariff.action_validate()
        self.assertAlmostEqual(pallet._wms_resolve_risk_coverage_rate(), 0.5)
        self.env.company.wms_taux_assurance = 0.17

    def test_second_worked_example_100_pallets_8000dh(self):
        """Exemple : 100 palettes × 8 000 DH déclarés → 800 000 DH → 1 360 DH."""
        self._tariff("insurance", rate_insurance=0.17)
        pallets = self.env["wms.pallet"]
        for _i in range(100):
            pallets |= self._pallet(
                valuation_mode="declared_value", declared_value=8000.0
            )
        self.assertAlmostEqual(sum(pallets.mapped("declared_value")), 800000.0, places=2)
        self.assertAlmostEqual(
            sum(pallets.mapped("risk_coverage_amount")), 1360.0, places=2
        )


@tagged("post_install", "-at_install")
class TestWmsRiskRateFromContract(TestWmsPalletValuationBase):
    """Décision du 17 octobre 2026 : RISK se facture au taux négocié du
    contrat, la société n'en donnant que le défaut ; la grille tarifaire n'est
    plus la source du taux facturé."""

    def _bill_january(self, contract):
        move = self.env["contract.contract"]._generate_invoice_draft(
            contract, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31)
        )
        return move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_insurance"
        )

    def test_risk_is_billed_at_the_contract_rate_not_the_grid(self):
        self.contract.wms_risk_coverage_rate = 0.25
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        pallet = self._received_pallet(
            valuation_mode="declared_value", declared_value=10000.0
        )

        line = self._bill_january(self.contract)

        self.assertAlmostEqual(line.quantity * line.price_unit, 25.0, places=2)
        self.assertAlmostEqual(pallet.risk_coverage_amount, 25.0, places=2)

    def test_reception_insurance_follows_the_billed_coverage(self):
        """L'assurance estimée d'une réception est la couverture de ses
        palettes, aussi quand la facturation relit le taux du contrat."""
        self.contract.wms_risk_coverage_rate = 0.5
        picking_type = self.env["stock.picking.type"].search(
            [("code", "=", "incoming"), ("company_id", "=", self.env.company.id)],
            limit=1,
        )
        picking = self.env["stock.picking"].create(
            {"picking_type_id": picking_type.id, "owner_id": self.owner.id}
        )
        pallet = self._received_pallet(
            valuation_mode="declared_value",
            declared_value=10000.0,
            picking_id=picking.id,
        )
        # Sans tarif de couverture du contrat, le taux de la société.
        self.assertAlmostEqual(picking.wms_montant_assurance, 17.0, places=2)
        self._tariff("insurance", rate_insurance=0.5)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))

        line = self._bill_january(self.contract)

        self.assertAlmostEqual(pallet.risk_coverage_amount, 50.0, places=2)
        self.assertAlmostEqual(
            picking.wms_montant_assurance, line.quantity * line.price_unit, places=2
        )

    def test_contract_without_its_own_rate_bills_the_company_rate(self):
        # Écrit par l'ancien nom, que la couche client écrit encore : il mène
        # au taux des paramètres, la seule source.
        self.env.company.wms_insurance_rate = 0.4
        owner = self.env["res.partner"].create({"name": "Client sans taux"})
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat sans taux négocié",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
            }
        )
        contract.action_wms_validate()
        self.assertAlmostEqual(contract.wms_risk_coverage_rate, 0.4, places=4)
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "insurance",
                "rate_insurance": 0.17,
            }
        ).action_validate()
        self._insurance_line(contract=contract)
        self._received_pallet(
            owner=owner, valuation_mode="declared_value", declared_value=10000.0
        )

        line = self._bill_january(contract)

        self.assertAlmostEqual(line.quantity * line.price_unit, 40.0, places=2)

    def test_settings_rate_alone_bills_the_coverage_of_a_new_contract(self):
        """La société n'a qu'un taux : celui des paramètres (Inventaire).

        Une société qui ne règle que ``wms_taux_assurance`` donne ce taux à un
        nouveau contrat, et la couverture est facturée, au lieu d'un taux nul
        qui ne facturait rien, sans erreur.
        """
        self.env.company.wms_taux_assurance = 0.17
        owner = self.env["res.partner"].create({"name": "Client taux réglé"})
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat au taux des paramètres",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
            }
        )
        contract.action_wms_validate()
        self.assertAlmostEqual(contract.wms_risk_coverage_rate, 0.17, places=4)
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "insurance",
                "rate_insurance": 0.17,
            }
        ).action_validate()
        self._insurance_line(contract=contract)
        pallet = self._received_pallet(
            owner=owner, valuation_mode="declared_value", declared_value=10000.0
        )

        line = self._bill_january(contract)

        self.assertAlmostEqual(line.quantity * line.price_unit, 17.0, places=2)
        self.assertAlmostEqual(pallet.risk_coverage_amount, 17.0, places=2)

    def test_invoiced_pallet_keeps_its_amount_when_the_contract_rate_changes(self):
        self.contract.wms_risk_coverage_rate = 0.25
        pallet = self._received_pallet(
            valuation_mode="declared_value", declared_value=10000.0
        )
        pallet, _move, line = self._invoice_risk_pallet(pallet)
        self.assertAlmostEqual(line.quantity * line.price_unit, 25.0, places=2)

        self.contract.wms_risk_coverage_rate = 1.0
        pallet._wms_refresh_risk_coverage_amount()

        self.assertAlmostEqual(pallet.risk_coverage_amount, 25.0, places=2)

    def test_only_a_tariff_validator_changes_the_rate_of_an_approved_contract(self):
        """Le taux facturé change comme une version tarifaire validée."""
        company = self.contract.company_id
        other_company = self.env["res.company"].create({"name": "Other risk rate company"})
        accountant = new_test_user(
            self.env,
            login="risk_rate_accountant",
            groups="account.group_account_manager",
            company_id=company.id,
            company_ids=[Command.set((company | other_company).ids)],
        )
        validator = new_test_user(
            self.env,
            login="risk_rate_validator",
            groups="account.group_account_manager,wms_security.group_tariff_validate",
        )
        draft = self.env["contract.contract"].create(
            {"name": "Contrat en négociation", "partner_id": self.contract.partner_id.id}
        )
        draft.with_user(accountant).wms_risk_coverage_rate = 0.3
        self.assertAlmostEqual(draft.wms_risk_coverage_rate, 0.3, places=4)

        if self.contract.x_wms_validation_state == "draft":
            self.contract.action_wms_validate()
        with self.assertRaisesRegex(AccessError, "tariff validators"):
            self.contract.with_user(accountant).wms_risk_coverage_rate = 0.5
        # Le taux suit la société du contrat : en changer le recalcule.
        both_companies = self.contract.with_user(accountant).with_context(
            allowed_company_ids=(company | other_company).ids
        )
        with self.assertRaisesRegex(AccessError, "tariff validators"):
            both_companies.write({"company_id": other_company.id})
        self.assertEqual(self.contract.company_id, company)
        # Réécrire la société actuelle ne la change pas : rien n'est refusé.
        both_companies.write({"company_id": company.id})
        self.assertEqual(self.contract.company_id, company)
        self.contract.with_user(validator).wms_risk_coverage_rate = 0.5
        self.assertAlmostEqual(self.contract.wms_risk_coverage_rate, 0.5, places=4)

    def test_contract_rate_cannot_exceed_100_percent(self):
        with self.assertRaises(ValidationError):
            self.contract.wms_risk_coverage_rate = 100.5


@tagged("post_install", "-at_install")
class TestWmsRiskCoverageBilling(TestWmsPalletValuationBase):
    """FLOW-020 (UAT-04), INV-029 — facturée une seule fois, à la première
    entrée, jamais recalculée aux périodes suivantes."""

    def test_coverage_billed_once_across_three_months(self):
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        pallet = self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )

        jan = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31)
        )
        feb = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 2, 1), datetime.date(2026, 2, 28)
        )
        mar = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 3, 1), datetime.date(2026, 3, 31)
        )

        self.assertTrue(jan, "La facture de janvier doit porter la couverture")
        jan_insurance_lines = jan.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_insurance"
        )
        self.assertEqual(len(jan_insurance_lines), 1)
        self.assertAlmostEqual(jan_insurance_lines.quantity, 95.20, places=2)

        self.assertIsNone(
            feb, "Février ne doit porter aucune ligne de couverture (UAT-04)"
        )
        self.assertIsNone(
            mar, "Mars ne doit porter aucune ligne de couverture (UAT-04)"
        )

        pallet.invalidate_recordset()
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(
            pallet.risk_coverage_invoice_line_id, jan_insurance_lines
        )

    def test_risk_coverage_invoiced_is_one_way(self):
        """INV-029 : le drapeau ne revient à False que par l'annulation d'un
        brouillon jamais comptabilisé ; jamais par une écriture, même avec
        un contexte forgé."""
        pallet, move, linked_line = self._invoice_risk_pallet()
        replacement_line = (move.line_ids - linked_line)[:1]
        self.assertTrue(replacement_line)
        released = {"risk_coverage_invoiced": False, "risk_coverage_invoice_line_id": False}

        with self.assertRaises(UserError):
            pallet.write({"risk_coverage_invoiced": False})
        with self.assertRaises(UserError):
            pallet.write({"risk_coverage_invoice_line_id": False})
        with self.assertRaises(UserError):
            pallet.write(
                {"risk_coverage_invoice_line_id": replacement_line.id}
            )
        with self.assertRaises(UserError):
            pallet.with_context(_wms_risk_link_capability=True).write(
                {"risk_coverage_invoiced": False}
            )
        with self.assertRaises(UserError):
            pallet.with_context(_wms_risk_coverage_release=True).write(released)
        with self.assertRaises(UserError):
            pallet.sudo().write(released)

        pallet.invalidate_recordset()
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, linked_line)

    def test_risk_coverage_of_a_posted_invoice_is_never_released(self):
        """Comptabilisée, la facture ne rend pas sa couverture, pas même
        par la libération interne : elle passe par un avoir."""
        pallet, move, linked_line = self._invoice_risk_pallet()
        move.action_wms_invoice_validate()
        move.action_wms_invoice_confirm()
        self.assertEqual(move.state, "posted")

        with self.assertRaises(UserError):
            self.env["wms.pallet"]._wms_release_risk_coverage(linked_line)
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            move.button_cancel()
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            move.button_draft()

        pallet.invalidate_recordset()
        self.assertEqual(move.state, "posted")
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, linked_line)

    def test_risk_coverage_link_fields_reject_all_caller_create_values(self):
        caller_values = [
            ("risk_coverage_invoiced", False),
            ("risk_coverage_invoiced", True),
            ("risk_coverage_invoice_line_id", False),
        ]
        for field_name, value in caller_values:
            with self.subTest(field=field_name, value=value), self.assertRaises(
                UserError
            ):
                self._pallet(**{field_name: value})

    def _assert_risk_pallet_deletion_is_blocked(self, pallet, move, actor):
        linked_line = pallet.risk_coverage_invoice_line_id
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            actor.unlink()

        pallet.invalidate_recordset()
        self.assertTrue(pallet.exists())
        self.assertTrue(move.exists())
        self.assertTrue(linked_line.exists())
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, linked_line)
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            move.unlink()

    def test_stock_manager_cannot_delete_risk_invoiced_pallet(self):
        pallet, move, _linked_line = self._invoice_risk_pallet()
        stock_manager = new_test_user(
            self.env,
            login="task055_stock_manager_unlink",
            groups="stock.group_stock_manager",
        )

        self._assert_risk_pallet_deletion_is_blocked(
            pallet, move, pallet.with_user(stock_manager)
        )

    def test_sudo_cannot_delete_risk_invoiced_pallet(self):
        pallet, move, _linked_line = self._invoice_risk_pallet()

        self._assert_risk_pallet_deletion_is_blocked(pallet, move, pallet.sudo())

    def test_risk_linked_draft_writes_are_blocked_and_its_cancel_releases(self):
        self._tariff("insurance", rate_insurance=0.17)
        contract_line = self._insurance_line(date_start=datetime.date(2026, 1, 1))
        pallet = self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31)
        )
        linked_line = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == contract_line
        )
        pallet.invalidate_recordset()
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, linked_line)

        with self.assertRaises(UserError):
            move.write({"x_wms_period_end": datetime.date(2026, 2, 1)})
        with self.assertRaises(UserError):
            linked_line.write({"quantity": linked_line.quantity + 1})
        with self.assertRaises(UserError):
            linked_line.unlink()
        with self.assertRaises(UserError):
            move.unlink()

        pallet.invalidate_recordset()
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, linked_line)
        self.assertTrue(move.exists())

        # A draft never posted: its cancellation gives the coverage back to
        # the month-end billing, and the cancelled invoice stays cancelled.
        move.button_cancel()
        pallet.invalidate_recordset()
        self.assertEqual(move.state, "cancel")
        self.assertFalse(pallet.risk_coverage_invoiced)
        self.assertFalse(pallet.risk_coverage_invoice_line_id)
        accountant = new_test_user(
            self.env,
            login="draft_release_accountant",
            groups="base.group_user,account.group_account_manager",
            company_id=self.env.company.id,
        )
        cancelled = move.with_user(accountant)
        with self.assertRaisesRegex(UserError, "cannot come back"):
            cancelled.button_draft()
        with self.assertRaisesRegex(UserError, "cannot come back"):
            cancelled.write({"state": "draft"})
        self.assertEqual(move.state, "cancel")

    def test_risk_linked_invoice_allows_non_financial_chatter(self):
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime(2026, 1, 10, 8, 0, 0),
        )
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31)
        )
        move.message_post(body="TASK-055 chatter remains allowed")
        self.assertEqual(move.state, "draft")

    def test_move_create_failure_after_insurance_leaves_flag_untouched(self):
        """F-1 (INV-029, fix cycle 1) : un échec de ``account.move.create()``
        survenant après que ``_qty_insurance`` a déjà tourné pour ce contrat
        ne doit JAMAIS laisser une palette marquée ``risk_coverage_invoiced
        =True`` sans qu'aucune facture n'existe réellement.

        Emprunte volontairement le chemin réel du cron
        (``action_wms_billing_month_end``, qui attrape ``Exception`` par
        contrat sans ``self.env.cr.savepoint()``) plutôt que l'appel direct
        à ``_generate_invoice_draft`` utilisé par les autres tests de ce
        fichier : c'est précisément ce chemin par-contrat que le correctif
        F-1 met en cause. Avant le correctif, ``_qty_insurance`` posait
        ``risk_coverage_invoiced=True`` avant même l'appel à
        ``account.move.create()`` — ce test aurait donc échoué (rouge) sur
        le code d'avant correctif, où la palette restait marquée facturée
        malgré l'absence de toute facture.
        """
        self._tariff("insurance", rate_insurance=0.17)
        self._insurance_line(date_start=datetime.date(2026, 1, 1))
        today = datetime.date.today()
        pallet = self._received_pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            reception_datetime=datetime.datetime.combine(
                today, datetime.time(8, 0, 0)
            ),
        )

        move_count_before = self.env["account.move"].search_count(
            [("x_wms_contract_id", "=", self.contract.id)]
        )

        with patch.object(
            type(self.env["account.move"]),
            "create",
            side_effect=RuntimeError("TASK-055 F-1: simulated create() failure"),
        ):
            # Le vrai point d'entrée du cron mensuel : par-contrat
            # try/except sans savepoint (contract_contract.py,
            # action_wms_billing_month_end).
            self.env["contract.contract"].action_wms_billing_month_end()

        pallet.invalidate_recordset()
        self.assertFalse(
            pallet.risk_coverage_invoiced,
            "Un échec de account.move.create() survenant après le calcul "
            "de _qty_insurance ne doit jamais laisser la palette marquée "
            "facturée sans facture réelle (INV-029) : le drapeau à sens "
            "unique ne doit être posé qu'après le succès réel de la "
            "création de la facture.",
        )
        self.assertFalse(
            pallet.risk_coverage_invoice_line_id,
            "Aucune ligne de facture ne doit être rattachée : aucune "
            "facture n'a été créée pour ce contrat/cette période.",
        )
        self.assertEqual(
            self.env["account.move"].search_count(
                [("x_wms_contract_id", "=", self.contract.id)]
            ),
            move_count_before,
            "Aucune facture ne doit avoir été créée pour ce contrat/cette "
            "période après l'échec de account.move.create().",
        )


@tagged("post_install", "-at_install")
class TestWmsPalletValuationRestrictedWrite(TestWmsPalletValuationBase):
    """INV-033 — après facturation, declared_value/unit_price_kg ne sont
    modifiables que par un profil habilité, et la modification est tracée
    (auditlog)."""

    def _invoiced_pallet(self):
        pallet = self._received_pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        pallet, _move, _linked_line = self._invoice_risk_pallet(pallet)
        return pallet

    def test_unauthorized_user_cannot_edit_after_invoicing(self):
        pallet = self._invoiced_pallet()
        stranger = self.env["res.users"].create(
            {
                "name": "Magasinier",
                "login": "wms_stranger_task055@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(UserError):
            pallet.with_user(stranger).write({"declared_value": 1.0})
        with self.assertRaises(UserError):
            pallet.with_user(stranger).write({"unit_price_kg": 1.0})

    def test_new_right_alone_cannot_edit_invoiced_pallet_without_reception(self):
        pallet = self._invoiced_pallet()
        self.assertFalse(pallet.picking_id)
        authorized_after_validation = self._new_right_only_user(
            "wms_post_validation_only@example.com"
        )
        self.assertTrue(authorized_after_validation.has_group(
            "wms_security.group_declared_value_after_validation"
        ))
        self.assertFalse(authorized_after_validation.has_group(
            "wms_security.group_tariff_validate"
        ))

        with self.assertRaisesRegex(UserError, "Tarifs : validation"):
            pallet.with_user(authorized_after_validation).write(
                {"unit_price_kg": 71.0}
            )
        self.assertEqual(pallet.unit_price_kg, 70.0)

    def _new_right_only_user(self, login, manager=False):
        return self.env["res.users"].create(
            {
                "name": "Declared value right without Tariffs",
                "login": login,
                "group_ids": [(6, 0, [
                    self.env.ref(
                        "stock.group_stock_manager"
                        if manager
                        else "stock.group_stock_user"
                    ).id,
                    self.env.ref(
                        "wms_security.group_declared_value_after_validation"
                    ).id,
                ])],
            }
        )

    def test_new_right_alone_can_edit_invoiced_pallet_from_done_reception(self):
        pallet = self._invoiced_pallet()
        picking = self._validated_picking()
        pallet.sudo().write({"picking_id": picking.id})
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.picking_id.state, "done")
        authorized = self._new_right_only_user(
            "wms_post_validation_invoiced_done@example.com", manager=True
        )

        pallet.with_user(authorized).write({"unit_price_kg": 71.0})
        self.assertEqual(pallet.unit_price_kg, 71.0)
        pallet.with_user(authorized).write({"picking_id": False})
        with self.assertRaisesRegex(UserError, "Tarifs : validation"):
            pallet.with_user(authorized).write({"unit_price_kg": 72.0})

    def test_invoiced_pallet_attach_to_done_reception_needs_both_rights(self):
        pallet = self._invoiced_pallet()
        picking = self._validated_picking()
        authorized = self._new_right_only_user(
            "wms_post_validation_attach_invoiced@example.com", manager=True
        )
        tariff = self._stock_user(
            "wms_tariff_attach_invoiced@example.com", authorized=True, manager=True
        )

        with self.assertRaisesRegex(UserError, "Tarifs : validation"):
            pallet.with_user(authorized).write({"picking_id": picking.id})
        with self.assertRaisesRegex(UserError, "Valeur déclarée après validation"):
            pallet.with_user(tariff).write({"picking_id": picking.id})

        dg = self._stock_user(
            "wms_dg_attach_invoiced@example.com", dg=True, manager=True
        )
        pallet.with_user(dg).write({"picking_id": picking.id})
        self.assertEqual(pallet.picking_id, picking)

    def test_authorized_group_can_edit_after_invoicing(self):
        pallet = self._invoiced_pallet()
        authorized = self.env["res.users"].create(
            {
                "name": "Responsable Tarifs",
                "login": "wms_authorized_task055@example.com",
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_security.group_tariff_validate"
                            ).id,
                        ],
                    )
                ],
            }
        )
        pallet.with_user(authorized).write({"unit_price_kg": 71.0})
        self.assertAlmostEqual(pallet.unit_price_kg, 71.0, places=2)

    def test_invoiced_pallet_keeps_its_billed_amount_after_an_edit(self):
        """Une palette facturée garde le montant que porte sa facture : ni la
        valeur corrigée par un profil habilité, ni une correction du client
        par un responsable du stock ne réécrivent sa couverture."""
        pallet = self._invoiced_pallet()
        line = pallet.risk_coverage_invoice_line_id
        billed = line.quantity * line.price_unit
        authorized = self._stock_user(
            "wms_frozen_amount_task055@example.com", authorized=True
        )
        pallet.with_user(authorized).write({"unit_price_kg": 71.0})
        self.assertAlmostEqual(pallet.declared_value, 800.0 * 71.0, places=2)
        self.assertAlmostEqual(pallet.risk_coverage_amount, billed, places=2)

        # Le nouveau client, sans contrat, prendrait le taux de la société ;
        # tant que la facture n'est pas créditée, la correction est refusée.
        self.env.company.wms_taux_assurance = 0.5
        manager = self._stock_user(
            "wms_frozen_amount_manager@example.com", manager=True
        )
        other = self.env["res.partner"].create({"name": "Autre client"})
        pallet.with_user(manager).write({"state": "draft"})
        with self.assertRaises(UserError):
            pallet.with_user(manager).write({"owner_id": other.id})
        self.assertAlmostEqual(pallet.risk_coverage_amount, billed, places=2)

    # ── Client d'une palette dont la couverture est facturée ──

    def _approve(self, move):
        move.action_wms_invoice_validate()
        move.action_wms_invoice_confirm()
        self.assertEqual(move.state, "posted")

    def _credit(self, move, ratio=1.0):
        """Un avoir comptabilisé, du total de la facture ou d'une part."""
        refund = move._reverse_moves()
        if ratio != 1.0:
            for refund_line in refund.invoice_line_ids:
                refund_line.quantity = refund_line.quantity * ratio
        self._approve(refund)
        self.assertEqual(move._wms_is_fully_reversed(), ratio == 1.0)
        return refund

    def _manager_reopening(self, pallet, login):
        """Seul un responsable du stock ramène une palette reçue en brouillon,
        ce qui rouvre son client (``wms_pallet``)."""
        manager = self._stock_user(login, manager=True)
        pallet.with_user(manager).write({"state": "draft"})
        return pallet.with_user(manager)

    def test_client_change_refused_while_coverage_invoiced(self):
        """Facturée au client A, la couverture y reste : changer le client de
        la palette tant que la facture n'est pas créditée laisserait la
        couverture sur A, et B ne serait jamais facturé."""
        pallet = self._invoiced_pallet()
        move = pallet.risk_coverage_invoice_line_id.move_id
        client_b = self.env["res.partner"].create({"name": "Client B"})
        as_manager = self._manager_reopening(
            pallet, "wms_owner_lock_manager@example.com"
        )
        with self.assertRaisesRegex(UserError, "Credit that invoice first"):
            as_manager.write({"owner_id": client_b.id})
        self._approve(move)
        with self.assertRaisesRegex(UserError, "Credit that invoice first"):
            as_manager.write({"owner_id": client_b.id})
        # Un avoir partiel ne crédite pas la couverture entière.
        self._credit(move, ratio=0.5)
        with self.assertRaisesRegex(UserError, "Credit that invoice first"):
            as_manager.write({"owner_id": client_b.id})
        self.assertEqual(pallet.owner_id, self.owner)
        line = pallet.risk_coverage_invoice_line_id
        # Le même client réécrit ne change rien et passe.
        as_manager.write({"owner_id": self.owner.id})
        # Le superutilisateur n'est pas arrêté, comme aux autres gardes ; sans
        # avoir entier, la couverture reste réglée par la facture de A.
        pallet.sudo().write({"owner_id": client_b.id})
        self.assertEqual(pallet.owner_id, client_b)
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, line)

    def _client_contract(self, client, rate):
        """Un contrat validé de ``client`` qui facture la couverture au taux
        ``rate`` depuis janvier, et sa ligne de couverture."""
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat %s" % client.name,
                "partner_id": client.id,
                "company_id": self.env.company.id,
                "wms_risk_coverage_rate": rate,
            }
        )
        contract.action_wms_validate()
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "insurance",
                "rate_insurance": rate,
            }
        )
        tariff.action_validate()
        return contract, self._insurance_line(contract=contract)

    def test_client_change_after_credit_note_bills_the_new_client(self):
        """Facture de A créditée en entier : le client se corrige, la
        couverture quitte la facture de A et revient à la facturation, au
        taux du contrat de B, que sa fin de mois facture."""
        pallet = self._invoiced_pallet()
        line = pallet.risk_coverage_invoice_line_id
        move = line.move_id
        billed_qty = line.quantity
        self._approve(move)
        refund = self._credit(move)
        client_b = self.env["res.partner"].create({"name": "Client B"})
        contract_b, line_b = self._client_contract(client_b, 0.25)
        as_manager = self._manager_reopening(
            pallet, "wms_owner_credited_manager@example.com"
        )
        as_manager.write({"owner_id": client_b.id})
        as_manager.write({"state": "stored"})

        self.assertEqual(pallet.owner_id, client_b)
        self.assertFalse(pallet.risk_coverage_invoiced)
        self.assertFalse(pallet.risk_coverage_invoice_line_id)
        # Rendue au calcul : 800 kg × 70 = 56 000, au taux de B (0,25 %).
        self.assertAlmostEqual(pallet.risk_coverage_amount, 140.0, places=2)

        # La facture créditée de A n'est pas touchée.
        self.assertTrue(line.exists())
        self.assertEqual(line.quantity, billed_qty)
        self.assertEqual((move.state, refund.state), ("posted", "posted"))
        self.assertTrue(move._wms_is_fully_reversed())
        with self.assertRaises(UserError):
            move.button_draft()

        # La fin de mois suivante de B la prend en retard.
        self.assertIn(pallet, line_b._wms_late_items(datetime.date(2026, 2, 1)))
        # Et la facture de B pour janvier la couvre, à son montant.
        move_b = self.env["contract.contract"]._generate_invoice_draft(
            contract_b, datetime.date(2026, 1, 1), datetime.date(2026, 1, 31)
        )
        risk_b = move_b.invoice_line_ids.filtered(
            lambda invoice_line: invoice_line.contract_line_id == line_b
        )
        self.assertAlmostEqual(risk_b.quantity, 140.0, places=2)
        pallet.invalidate_recordset()
        self.assertTrue(pallet.risk_coverage_invoiced)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, risk_b)

    def test_credited_release_requires_a_link_on_every_pallet(self):
        """La libération après avoir entier vérifie chaque palette : une
        palette sans ligne de facture, mêlée à une palette créditée, la fait
        refuser."""
        pallet = self._invoiced_pallet()
        move = pallet.risk_coverage_invoice_line_id.move_id
        self._approve(move)
        self._credit(move)
        unlinked = self._received_pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        release = {
            "risk_coverage_invoiced": False,
            "risk_coverage_invoice_line_id": False,
        }
        pallet._wms_check_credited_risk_coverage_release(release)
        with self.assertRaises(UserError):
            (pallet | unlinked)._wms_check_credited_risk_coverage_release(release)

    def test_draft_release_requires_a_link_on_every_pallet(self):
        """La libération d'un brouillon jamais comptabilisé vérifie aussi
        chaque palette : une palette sans ligne de facture la fait refuser."""
        pallet = self._invoiced_pallet()
        self.assertTrue(
            pallet.risk_coverage_invoice_line_id.move_id._wms_is_never_posted_draft()
        )
        unlinked = self._received_pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        release = {
            "risk_coverage_invoiced": False,
            "risk_coverage_invoice_line_id": False,
        }
        pallet._wms_check_risk_coverage_release(release)
        with self.assertRaises(UserError):
            (pallet | unlinked)._wms_check_risk_coverage_release(release)

    def test_client_change_refusal_hides_another_company_pallet(self):
        """Un responsable d'une autre société qui change le client d'une
        palette facturée reçoit un refus d'accès, pas le refus qui nomme la
        palette, son client et sa facture."""
        pallet = self._invoiced_pallet()
        invoice = pallet.risk_coverage_invoice_line_id.move_id
        other = self.env["res.company"].create({"name": "Other WMS company"})
        outsider = self._stock_user("wms_owner_other_company", manager=True)
        outsider.write({"company_ids": [(6, 0, other.ids)], "company_id": other.id})
        client_b = self.env["res.partner"].create({"name": "Client B"})
        with self.assertRaises(AccessError) as caught:
            pallet.with_user(outsider).with_context(
                allowed_company_ids=other.ids
            ).write({"owner_id": client_b.id})
        message = str(caught.exception)
        self.assertNotIn(invoice.display_name, message)
        self.assertNotIn(self.owner.display_name, message)
        self.assertEqual(pallet.owner_id, self.owner)

    def test_client_change_allowed_when_coverage_never_invoiced(self):
        pallet = self._received_pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        self.assertFalse(pallet.risk_coverage_invoice_line_id)
        client_b = self.env["res.partner"].create({"name": "Client B"})
        as_manager = self._manager_reopening(
            pallet, "wms_owner_unbilled_manager@example.com"
        )
        as_manager.write({"owner_id": client_b.id})
        self.assertEqual(pallet.owner_id, client_b)

    def test_edit_before_invoicing_is_never_restricted(self):
        pallet = self._pallet(
            valuation_mode="weight", weight=800.0, unit_price_kg=70.0
        )
        pallet.write({"unit_price_kg": 72.0})
        self.assertAlmostEqual(pallet.unit_price_kg, 72.0, places=2)

    def test_auditlog_rule_targets_wms_pallet(self):
        """Même patron que wms_zone_constraint : une règle auditlog déclarée
        en donnée, sur wms.pallet, pour tracer les écritures."""
        rule = self.env.ref(
            "wms_3pl_billing.auditlog_rule_wms_pallet_valuation",
            raise_if_not_found=False,
        )
        self.assertTrue(rule, "La règle d'audit doit être déclarée")
        self.assertEqual(rule.model_id.model, "wms.pallet")
        self.assertTrue(rule.log_write)

    # ── Écart 13 : le verrou mord aussi à la validation de la réception ──

    def _incoming_picking(self):
        """Réception incoming confirmée et réservée, pas encore validée."""
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        picking_type = self.env["stock.picking.type"].search(
            [("warehouse_id", "=", warehouse.id), ("code", "=", "incoming")],
            limit=1,
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": self.env.ref(
                    "stock.stock_location_suppliers"
                ).id,
                "location_dest_id": warehouse.lot_stock_id.id,
                "wms_valeur_declaree": 1000.0,
                "owner_id": self.owner.id,
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 1.0,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        if move.move_line_ids:
            move.move_line_ids.write({"quantity": 1.0, "owner_id": self.owner.id})
        else:
            self.env["stock.move.line"].create(
                {
                    "move_id": move.id,
                    "picking_id": picking.id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "quantity": 1.0,
                    "owner_id": self.owner.id,
                    "location_id": picking.location_id.id,
                    "location_dest_id": picking.location_dest_id.id,
                }
            )
        return picking

    def _validated_picking(self):
        """Réception incoming validée (state == 'done'), non facturée.

        Contourne la garde « fiche de contrôle obligatoire » de
        ``wms_reception_control`` : cette classe est ``post_install``
        (héritée de ``TestWmsPalletValuationBase``) et ``button_validate()``
        y rencontrerait sinon une garde que ses voisins non tagués ne voient
        jamais.

        Le contournement remplace la méthode de cette seule classe par un
        appel à sa propre suite, au lieu d'entrer dans la chaîne par
        ``super(control_class, picking)`` : cette forme-là reprend la
        résolution APRÈS la classe, donc elle enjambait aussi toutes les
        surcharges des modules chargés après ``wms_reception_control`` — un
        ensemble qui suit l'ordre de chargement et qu'un test ne maîtrise
        pas, alors qu'il contient précisément la garde de
        ``wms_reception_valuation`` que ce fixture doit traverser.

        Le jumeau de ``common_invoice_generation._validate_fixture_picking``
        porte encore l'ancienne forme ; il est hors du périmètre de cette
        tâche.
        """
        picking = self._incoming_picking()
        self._validate_picking(picking)
        return picking

    def _validate_picking(self, picking):
        protected = picking.with_context(skip_backorder=True)
        control_class = next(
            (
                model_class
                for model_class in type(protected).__mro__
                if model_class.__module__.startswith(
                    "odoo.addons.wms_reception_control."
                )
            ),
            None,
        )
        if control_class:
            with patch.object(
                control_class,
                "button_validate",
                lambda pickings: super(control_class, pickings).button_validate(),
            ):
                protected.button_validate()
        else:
            protected.button_validate()
        self.assertEqual(picking.state, "done")
        return picking

    def _validated_pallet(self):
        """La palette est liée AVANT la validation, comme au quai : c'est la
        réception qui se ferme sur elle, et non la palette qui rejoint une
        réception close — chemin que la porte de création refuse désormais."""
        picking = self._incoming_picking()
        pallet = self._pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            picking_id=picking.id,
        )
        self._validate_picking(picking)
        return pallet

    def _stock_user(self, login, authorized=False, manager=False, dg=False):
        """Stock access with optional tariff right or DG role."""
        groups = [
            self.env.ref(
                "stock.group_stock_manager"
                if manager
                else "stock.group_stock_user"
            ).id
        ]
        if authorized:
            groups.append(
                self.env.ref("wms_security.group_tariff_validate").id
            )
        if dg:
            groups.append(self.env.ref("wms_3pl_billing.group_dg").id)
        return self.env["res.users"].create(
            {
                "name": (
                    "Direction" if dg else "Responsable Tarifs" if authorized else "Magasinier"
                ),
                "login": login,
                "group_ids": [(6, 0, groups)],
            }
        )

    def test_unauthorized_user_cannot_edit_after_reception_validated(self):
        """La réception d'origine est validée mais pas encore facturée :
        le verrou doit mordre quand même (écart 13)."""
        pallet = self._validated_pallet()
        self.assertFalse(pallet.risk_coverage_invoiced)
        stranger = self.env["res.users"].create(
            {
                "name": "Magasinier",
                "login": "wms_stranger_reception_gate@example.com",
                "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(UserError) as caught:
            pallet.with_user(stranger).write({"declared_value": 1.0})
        self.assertIn("validée", str(caught.exception))
        self.assertNotIn("facturée", str(caught.exception))

    def test_finance_without_dg_cannot_change_validated_pallet_value(self):
        pallet = self._validated_pallet()
        finance = self.env["res.users"].create({
            "name": "Finance without DG",
            "login": "wms_pallet_finance_no_dg@example.com",
            "group_ids": [(6, 0, [
                self.env.ref("stock.group_stock_user").id,
                self.env.ref("wms_security.group_finance").id,
            ])],
        })
        self.assertTrue(finance.has_group("wms_security.group_tariff_validate"))
        self.assertFalse(finance.has_group(
            "wms_security.group_declared_value_after_validation"
        ))

        for vals in (
            {"declared_value": 1.0},
            {"unit_price_kg": 71.0},
            {"weight": 900.0},
            {"valuation_mode": "declared_value"},
            {"picking_id": False},
        ):
            with self.subTest(vals=vals):
                with self.assertRaisesRegex(
                    UserError, "Valeur déclarée après validation"
                ):
                    pallet.with_user(finance).write(vals)
        self.assertEqual(pallet.unit_price_kg, 70.0)
        self.assertEqual(pallet.picking_id.state, "done")

    def test_dg_implies_right_and_can_correct_both_values(self):
        pallet = self._validated_pallet()
        picking = self._validated_picking()
        dg = self._stock_user("wms_declared_dg@example.com", dg=True)
        self.assertTrue(dg.has_group(
            "wms_security.group_declared_value_after_validation"
        ))

        pallet.with_user(dg).write({"unit_price_kg": 71.0})
        picking.with_user(dg).write({"wms_valeur_declaree": 750.0})

        self.assertEqual(pallet.unit_price_kg, 71.0)
        self.assertEqual(picking.wms_valeur_declaree, 750.0)

    def test_nondg_can_rewrite_existing_pallet_sum_but_not_change_it(self):
        pallet = self._validated_pallet()
        picking = pallet.picking_id
        finance = self._stock_user(
            "wms_declared_same_sum@example.com", authorized=True
        )
        total = pallet.declared_value

        picking.with_user(finance).write({"wms_valeur_declaree": total})
        with self.assertRaises(UserError):
            picking.with_user(finance).write({"wms_valeur_declaree": total + 1.0})

        self.assertEqual(picking.wms_valeur_declaree, total)

    def test_finance_cannot_create_or_delete_on_done_reception_but_dg_can(self):
        picking = self._validated_picking()
        pallet = self._validated_pallet()
        finance = self.env["res.users"].create({
            "name": "Finance stock manager without DG",
            "login": "wms_declared_finance_manager@example.com",
            "group_ids": [(6, 0, [
                self.env.ref("stock.group_stock_manager").id,
                self.env.ref("wms_security.group_finance").id,
            ])],
        })
        vals = self._pallet_vals(
            valuation_mode="declared_value", declared_value=99000.0
        )
        with self.assertRaisesRegex(UserError, "Valeur déclarée après validation"):
            self.env["wms.pallet"].with_user(finance).with_context(
                default_picking_id=picking.id
            ).create(vals)
        with self.assertRaisesRegex(UserError, "Valeur déclarée après validation"):
            pallet.with_user(finance).unlink()

        dg = self._stock_user(
            "wms_declared_dg_manager@example.com", manager=True, dg=True
        )
        created = self._pallet_as(
            dg, valuation_mode="declared_value", declared_value=99000.0,
            picking_id=picking.id,
        )
        self.assertEqual(created.picking_id, picking)
        created.with_user(dg).unlink()
        self.assertFalse(created.exists())

    def test_superuser_keeps_post_validation_exception(self):
        pallet = self._validated_pallet()
        picking = self._validated_picking()

        pallet.sudo().write({"unit_price_kg": 72.0})
        picking.sudo().write({"wms_valeur_declaree": 760.0})

        self.assertEqual(pallet.unit_price_kg, 72.0)
        self.assertEqual(picking.wms_valeur_declaree, 760.0)

    def test_authorized_group_can_edit_after_reception_validated(self):
        pallet = self._validated_pallet()
        authorized = self.env["res.users"].create(
            {
                "name": "Direction (réception)",
                "login": "wms_authorized_reception_gate@example.com",
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_3pl_billing.group_dg"
                            ).id,
                        ],
                    )
                ],
            }
        )
        pallet.with_user(authorized).write({"unit_price_kg": 71.0})
        self.assertAlmostEqual(pallet.unit_price_kg, 71.0, places=2)

    def test_edit_before_reception_validation_is_never_restricted(self):
        """La fenêtre avant validation reste libre — ne casse pas la saisie
        normale à l'arrivée du camion.

        La palette est liée à une réception encore NON validée : c'est le
        prédicat lui-même qui est exercé. Une palette sans réception du tout
        passerait aussi bien sous une garde écrite par erreur sur la seule
        présence du lien, et ne prouverait donc rien.
        """
        picking = self._incoming_picking()
        pallet = self._pallet(
            valuation_mode="weight",
            weight=800.0,
            unit_price_kg=70.0,
            picking_id=picking.id,
        )
        self.assertTrue(pallet.picking_id)
        self.assertNotEqual(pallet.picking_id.state, "done")
        pallet.write({"unit_price_kg": 72.0})
        self.assertAlmostEqual(pallet.unit_price_kg, 72.0, places=2)

    def test_valuation_mode_switch_after_validation_is_restricted(self):
        """``declared_value`` est calculé depuis ``valuation_mode`` : geler la
        valeur sans geler le mode ne gèle rien — le magasinier bascule le mode
        et la valeur suit."""
        pallet = self._validated_pallet()
        self.assertFalse(pallet.risk_coverage_invoiced)
        before = pallet.declared_value
        stranger = self._stock_user("wms_stranger_mode_gate@example.com")
        with self.assertRaises(UserError) as caught:
            pallet.with_user(stranger).write(
                {"valuation_mode": "declared_value"}
            )
        self.assertIn("validée", str(caught.exception))
        self.assertNotIn("facturée", str(caught.exception))
        pallet.invalidate_recordset()
        self.assertAlmostEqual(pallet.declared_value, before, places=2)

    def test_weight_change_after_validation_is_restricted(self):
        """``weight`` est l'autre terme du calcul, et le plus facile à
        réécrire : 800 kg deviennent 900 et la valeur déclarée avec."""
        pallet = self._validated_pallet()
        before = pallet.declared_value
        stranger = self._stock_user("wms_stranger_weight_gate@example.com")
        with self.assertRaises(UserError) as caught:
            pallet.with_user(stranger).write({"weight": 900.0})
        self.assertIn("validée", str(caught.exception))
        pallet.invalidate_recordset()
        self.assertAlmostEqual(pallet.declared_value, before, places=2)

    def test_unlinking_the_validated_reception_is_restricted(self):
        """La borne ne doit pas être détachable : sans cette garde, délier la
        palette lève le gel, on modifie, puis on relie."""
        pallet = self._validated_pallet()
        stranger = self._stock_user("wms_stranger_unlink_gate@example.com")
        with self.assertRaises(UserError) as caught:
            pallet.with_user(stranger).write({"picking_id": False})
        self.assertIn("validée", str(caught.exception))
        pallet.invalidate_recordset()
        self.assertTrue(pallet.picking_id)

    def test_attaching_a_pallet_to_a_validated_reception_is_restricted(self):
        """L'autre sens du même contournement : plutôt que de modifier une
        palette liée, on en fabrique une à la valeur voulue puis on la
        rattache — l'agrégat de la réception validée bouge tout autant."""
        validated = self._validated_picking()
        free = self._pallet(
            valuation_mode="declared_value", declared_value=99000.0
        )
        stranger = self._stock_user("wms_stranger_attach_gate@example.com")
        with self.assertRaises(UserError) as caught:
            free.with_user(stranger).write({"picking_id": validated.id})
        self.assertIn("validée", str(caught.exception))
        free.invalidate_recordset()
        self.assertFalse(free.picking_id)

    def test_creating_a_pallet_on_a_validated_reception_is_restricted(self):
        """Et sans passer par une écriture : la création directe sur la
        réception close ferait la même chose."""
        validated = self._validated_picking()
        stranger = self._stock_user("wms_stranger_create_gate@example.com")
        with self.assertRaises(UserError) as caught:
            self._pallet_as(
                stranger,
                valuation_mode="declared_value",
                declared_value=99000.0,
                picking_id=validated.id,
            )
        self.assertIn("validée", str(caught.exception))

    def test_deleting_a_pallet_of_a_validated_reception_is_restricted(self):
        """Le gel se contournerait par la corbeille : stock.group_stock_manager
        porte le droit de suppression sur wms.pallet sans être habilité aux
        tarifs."""
        pallet = self._validated_pallet()
        self.assertFalse(pallet.risk_coverage_invoiced)
        manager = self._stock_user(
            "wms_manager_unlink_gate@example.com", manager=True
        )
        with self.assertRaises(UserError) as caught:
            pallet.with_user(manager).unlink()
        self.assertIn("validée", str(caught.exception))
        self.assertTrue(pallet.exists())

    def test_authorized_group_can_delete_after_validation(self):
        """L'exception existe : la règle demande une autorisation restreinte,
        pas une immuabilité."""
        pallet = self._validated_pallet()
        authorized = self._stock_user(
            "wms_authorized_unlink_gate@example.com",
            dg=True,
            manager=True,
        )
        pallet.with_user(authorized).unlink()
        self.assertFalse(pallet.exists())

    def test_reception_with_pallets_still_refuses_manual_value(self):
        """Corollaire réception : avec des palettes liées,
        ``wms_valeur_declaree`` n'est pas pour autant en lecture seule — il
        est stocké et son inverse ne recopie rien, donc une écriture directe
        est persistée jusqu'à un recalcul qu'aucune palette inchangée ne
        déclenche."""
        pallet = self._validated_pallet()
        picking = pallet.picking_id
        self.assertTrue(picking.wms_pallet_ids)
        stranger = self._stock_user("wms_stranger_picking_gate@example.com")
        with self.assertRaises(UserError) as caught:
            picking.with_user(stranger).write({"wms_valeur_declaree": 1.0})
        self.assertIn("validée", str(caught.exception))

    def test_authorized_write_after_validation_leaves_chatter_trace(self):
        """« + historique ». Prouvé, pas supposé — compte les messages
        avant/après et vérifie que le champ modifié y figure."""
        pallet = self._validated_pallet()
        authorized = self.env["res.users"].create(
            {
                "name": "Direction (trace)",
                "login": "wms_authorized_reception_trace@example.com",
                "group_ids": [
                    (
                        6,
                        0,
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_3pl_billing.group_dg"
                            ).id,
                        ],
                    )
                ],
            }
        )
        # `mail.thread.create()` appelle inconditionnellement `_track_discard()`
        # en fin de création, ce qui gèle (« None ») le suivi de cette palette
        # jusqu'au prochain flush du curseur — sans quoi l'écriture qu'on veut
        # prouver ne serait jamais captée. `cr.flush()` (et non `env.flush_all()`,
        # qui ne vide pas la file `precommit`) purge cet état avant l'écriture
        # qu'on observe.
        self.env.cr.flush()
        # `AccountTestInvoicingCommon.setUpClass()` fige `tracking_disable` /
        # `mail_notrack` sur `self.env` (fixtures comptables volumineuses) :
        # sans ce contre-contexte, AUCUNE écriture de ce test de classe ne
        # serait jamais tracée, prouvé ou pas. On le lève explicitement pour
        # l'écriture qu'on observe.
        untracked_env = {"tracking_disable": False, "mail_notrack": False}
        message_count_before = len(pallet.message_ids)
        pallet.with_user(authorized).with_context(**untracked_env).write(
            {"unit_price_kg": 73.0}
        )
        self.env.cr.flush()
        pallet.invalidate_recordset()
        messages_after = pallet.message_ids
        self.assertGreater(
            len(messages_after),
            message_count_before,
            "Une modification autorisée doit laisser une trace dans le fil "
            "(Autorisation restreinte + historique).",
        )
        # Odoo 20 écrit le suivi dans le corps du message (« ancien → nouveau
        # (Libellé) ») ; les enregistrements de valeurs suivies n'existent
        # qu'avec le module optionnel mail_tracking.
        label = (
            self.env["ir.model.fields"]
            ._get("wms.pallet", "unit_price_kg")
            .field_description
        )
        self.assertIn(
            f"<i>({label})</i>",
            "".join(str(body) for body in messages_after.mapped("body")),
            "Le champ modifié doit apparaître dans les valeurs suivies.",
        )
