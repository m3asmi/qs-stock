# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-075 — Codes d'articles et structure de facture A/B.

Couvre :
- FLOW-073 / INV-108 / INV-109 : chaque ligne porte son code, son contrat
  d'origine et sa période.
- FLOW-074 / INV-110 : la rubrique sépare le couvert (A) du non-couvert (B),
  calculée jamais saisie.
- Cas limites : contrat non forfaitaire (pas de rubrique), service à
  quantité positive toujours en rubrique B.

Frontière : le montant du dépassement est calculé par
``contract_line._qty_forfait`` (TASK-057) — lu ici, jamais réécrit.

Cette frontière était autrefois plus large : la ligne "wms_forfait" portait
forfait et dépassement en UNE quantité, et basculait donc intégralement en
rubrique B dès le premier dépassement, laissant le sous-total A à zéro un
mois où le forfait avait pourtant été consommé. C'était contraire à INV-110
(rubrique A « si et seulement si » couvert par le forfait) et à FLOW-074
(sous-totaux distincts).

La scission se fait désormais au niveau de la LIGNE, pas du sous-total :
``_generate_invoice_draft_atomic`` émet une ligne par part, chacune marquée
``wms_forfait_portion``. Ce choix a été arbitré contre la scission au seul
sous-total, pour trois raisons : Odoo calcule TVA, compte de produit et
distribution analytique par ligne, son rapport de facture agrège les lignes
réelles, et un sous-total sans ligne correspondante n'a pas de pièce
justificative opposable. Le CGI marocain (art. 145-III-5°) exige au surplus
« les prix, quantité et nature » des services rendus, qu'une ligne fusionnée
ne peut énoncer pour deux prestations à la fois.

Le total facturé, lui, n'a pas bougé : seule sa présentation change.

Test Requirement 1 (les cinq produits livrés, avec leur unité) vérifie la
donnée du déploiement : ``test_five_billing_products_exist`` est dans la recette du déploiement.
Les tests ci-dessous créent les
prestations du catalogue qu'ils facturent.
"""
import datetime

from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase


def _manual_wms_invoice(env, contract, lines_and_qty, period_start, period_end):
    """Construit une facture avec les briques réelles du moteur
    (contract.contract._wms_invoice_values / _wms_invoice_line_command /
    _wms_finalize_generated_invoice), en imposant la quantité de chaque
    ligne. Utile pour prouver la classification (code, rubrique) sans
    reconstruire les fixtures lourdes de _qty_insurance ou dépendre du
    calcul SERV (TASK-076) ou de wms_forfait_overrun (présent ou non selon
    la combinaison de modules installés) — cette fonction appelle
    exactement la même séquence que
    contract.contract._generate_invoice_draft_atomic, seule la source de la
    quantité change.
    """
    Contract = env["contract.contract"]
    company = contract.company_id or env.company
    billing_model = Contract.with_company(company)
    invoice_vals = Contract._wms_invoice_values(
        contract, company, period_start, period_end
    )
    for entry in lines_and_qty:
        # Un 3e élément optionnel porte la part forfait/dépassement (INV-110),
        # comme le fait _generate_invoice_draft_atomic pour une ligne Forfait.
        line, qty = entry[0], entry[1]
        portion = entry[2] if len(entry) > 2 else False
        invoice_vals["invoice_line_ids"].append(
            Contract._wms_invoice_line_command(
                line, contract, company, qty, forfait_portion=portion
            )
        )
    return Contract._wms_finalize_generated_invoice(billing_model, invoice_vals, contract)


@tagged("post_install", "-at_install")
class TestWmsBillingLineTraceability(TestWmsInvoiceGenerationBase):
    """FLOW-073, INV-108, INV-109 — code, contrat d'origine, période."""

    def test_storage_line_carries_sto_code_contract_and_period(self):
        self._validate_and_confirm()
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        line = move.invoice_line_ids
        self.assertEqual(len(line), 1)
        self.assertEqual(line.wms_billing_code, "STO")
        self.assertEqual(line.wms_contract_origin_id, self.contract)
        self.assertEqual(line.wms_period_start, self.period_start)
        self.assertEqual(line.wms_period_end, self.period_end)
        # Contrat non forfaitaire (wms_contract_type non renseigné) : pas de
        # rubrique — Assumptions de la tâche, edge case explicite.
        self.assertFalse(line.wms_invoice_rubric)

    def _forfaitaire_contract(self, name):
        # Un client à lui : self.owner a déjà son contrat de facturation actif.
        owner = self.env["res.partner"].create({"name": "%s owner" % name})
        contract = self.env["contract.contract"].create(
            {
                "name": name,
                "partner_id": owner.id,
                "company_id": self.env.company.id,
                "wms_contract_type": "forfaitaire",
                "wms_forfait_monthly_amount": 5000.0,
                "wms_forfait_overrun_tariff": 220.0,
            }
        )
        contract.action_wms_validate()
        contract.action_wms_confirm_invoicing()
        return contract

    def test_risk_and_service_lines_carry_their_code(self):
        contract = self._forfaitaire_contract("QA Forfait RISK/SERV")
        risk_line, serv_line = self.env["contract.line"].create(
            [
                {
                    "contract_id": contract.id,
                    "product_id": self.product.id,
                    "name": "Couverture du risque",
                    "qty_type": "wms_insurance",
                    "price_unit": 1.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": self.period_start,
                },
                {
                    "contract_id": contract.id,
                    "product_id": self.product.id,
                    "name": "Re-palettisation",
                    "qty_type": "wms_service",
                    # TASK-076 : une ligne SERV nomme la prestation du catalogue
                    # qu'elle tarife. La quantité reste imposée par
                    # _manual_wms_invoice — ce test classe une ligne, il ne
                    # teste pas le calcul SERV.
                    "wms_service_catalog_id": self.env["wms.service.catalog"]
                    .create({"name": "Re-palettisation", "code": "QA_REPALL_TRACE"})
                    .id,
                    "price_unit": 1.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": self.period_start,
                },
            ]
        )
        move = _manual_wms_invoice(
            self.env,
            contract,
            [(risk_line, 850.0), (serv_line, 300.0)],
            self.period_start,
            self.period_end,
        )
        risk_inv_line = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.contract_line_id == risk_line
        )
        serv_inv_line = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.contract_line_id == serv_line
        )
        self.assertEqual(risk_inv_line.wms_billing_code, "RISK")
        self.assertEqual(risk_inv_line.wms_invoice_rubric, "A")
        self.assertEqual(serv_inv_line.wms_billing_code, "SERV")
        # INV-110 : tout Services accessoires est toujours en rubrique B.
        self.assertEqual(serv_inv_line.wms_invoice_rubric, "B")
        # INV-109 sur les deux lignes.
        for inv_line in (risk_inv_line, serv_inv_line):
            self.assertEqual(inv_line.wms_contract_origin_id, contract)
            self.assertEqual(inv_line.wms_period_start, self.period_start)
            self.assertEqual(inv_line.wms_period_end, self.period_end)
        # Aucun montant fantôme : les quantités imposées sont bien celles
        # facturées, rien n'a été recalculé par les nouveaux champs.
        self.assertAlmostEqual(risk_inv_line.quantity, 850.0, places=2)
        self.assertAlmostEqual(serv_inv_line.quantity, 300.0, places=2)


@tagged("post_install", "-at_install")
class TestWmsBillingRubric(TestWmsInvoiceGenerationBase):
    """FLOW-074, INV-110 — rubrique A/B sur un contrat forfaitaire."""

    def setUp(self):
        super().setUp()
        # Un client à lui : self.owner a déjà son contrat de facturation actif.
        forfait_owner = self.env["res.partner"].create({"name": "QA Forfait owner"})
        self.forfait_contract = self.env["contract.contract"].create(
            {
                "name": "QA Forfait Rubrique",
                "partner_id": forfait_owner.id,
                "company_id": self.env.company.id,
                "wms_contract_type": "forfaitaire",
                "wms_forfait_monthly_amount": 5000.0,
                "wms_forfait_overrun_tariff": 220.0,
            }
        )
        self.forfait_line = self.env["contract.line"].create(
            {
                "contract_id": self.forfait_contract.id,
                "product_id": self.product.id,
                "name": "Forfait 3PL",
                "qty_type": "wms_forfait",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        self.forfait_contract.action_wms_validate()
        self.forfait_contract.action_wms_confirm_invoicing()
        self.tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": self.forfait_contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 5000.0,
                "forfait_threshold": 900.0,
                "rate_overflow": 220.0,
            }
        )
        self.tariff.action_validate()

    def test_forfait_line_without_overrun_is_rubric_a(self):
        """Quantité = forfait_amount exactement (aucun dépassement ce
        mois-ci) : couverte par le forfait (rubrique A)."""
        move = _manual_wms_invoice(
            self.env,
            self.forfait_contract,
            [(self.forfait_line, 5000.0)],
            self.period_start,
            self.period_end,
        )
        line = move.invoice_line_ids
        self.assertEqual(line.wms_billing_code, "STO")
        self.assertEqual(line.wms_invoice_rubric, "A")

    def test_forfait_month_with_overrun_splits_into_rubric_a_and_b(self):
        """INV-110 — un mois de dépassement produit DEUX lignes : le forfait
        consommé en rubrique A (5000), le dépassement en rubrique B (11000).

        Ce test remplace ``test_forfait_line_with_overrun_is_rubric_b``, qui
        figeait la limite inverse : une ligne fusionnée de 16000 basculait
        ENTIÈREMENT en B, si bien que le sous-total A affichait zéro alors
        que le forfait avait été intégralement consommé. C'était contraire à
        INV-110 (rubrique A « si et seulement si » couvert par le forfait) et
        à FLOW-074 (sous-totaux distincts) — et une ligne unique ne peut de
        toute façon pas énoncer le prix et la quantité de chacune des deux
        prestations, ce que le CGI marocain (art. 145-III-5°) exige.
        """
        move = _manual_wms_invoice(
            self.env,
            self.forfait_contract,
            [
                (self.forfait_line, 5000.0, "forfait"),
                (self.forfait_line, 11000.0, "overrun"),
            ],
            self.period_start,
            self.period_end,
        )
        self.assertEqual(len(move.invoice_line_ids), 2)
        forfait_part = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.wms_forfait_portion == "forfait"
        )
        overrun_part = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.wms_forfait_portion == "overrun"
        )
        self.assertEqual(forfait_part.wms_invoice_rubric, "A")
        self.assertEqual(overrun_part.wms_invoice_rubric, "B")
        self.assertEqual(set(move.invoice_line_ids.mapped("wms_billing_code")), {"STO"})
        # Le sous-total A n'est PAS nul : c'est exactement le défaut corrigé.
        rubric_a_total = sum(
            move.invoice_line_ids.filtered(
                lambda inv_line: inv_line.wms_invoice_rubric == "A"
            ).mapped("price_subtotal")
        )
        rubric_b_total = sum(
            move.invoice_line_ids.filtered(
                lambda inv_line: inv_line.wms_invoice_rubric == "B"
            ).mapped("price_subtotal")
        )
        self.assertAlmostEqual(rubric_a_total, 5000.0, places=2)
        self.assertAlmostEqual(rubric_b_total, 11000.0, places=2)
        # Le total facturé est celui d'avant : seule la présentation change.
        self.assertAlmostEqual(move.amount_untaxed, 16000.0, places=2)

    def test_rubric_subtotals_are_distinct(self):
        """FLOW-074 — sous-totaux A et B distincts sur une même facture :
        forfait (A, 5000) + service accessoire (B, 300)."""
        serv_line = self.env["contract.line"].create(
            {
                "contract_id": self.forfait_contract.id,
                "product_id": self.product.id,
                "name": "Re-palettisation",
                "qty_type": "wms_service",
                # TASK-076 : la ligne SERV nomme sa prestation du catalogue.
                "wms_service_catalog_id": self.env["wms.service.catalog"]
                .create({"name": "Re-palettisation", "code": "QA_REPALL_RUBRIC"})
                .id,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        move = _manual_wms_invoice(
            self.env,
            self.forfait_contract,
            [(self.forfait_line, 5000.0), (serv_line, 300.0)],
            self.period_start,
            self.period_end,
        )
        rubric_a = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.wms_invoice_rubric == "A"
        )
        rubric_b = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.wms_invoice_rubric == "B"
        )
        self.assertAlmostEqual(sum(rubric_a.mapped("price_subtotal")), 5000.0, places=2)
        self.assertAlmostEqual(sum(rubric_b.mapped("price_subtotal")), 300.0, places=2)
        self.assertNotEqual(
            sum(rubric_a.mapped("price_subtotal")), sum(rubric_b.mapped("price_subtotal"))
        )


@tagged("post_install", "-at_install")
class TestWmsBillingRubricEdgeCases(TestWmsInvoiceGenerationBase):
    """Cas limites — contrat non forfaitaire : pas de rubrique du tout."""

    def test_non_forfaitaire_contract_has_no_rubric(self):
        self._validate_and_confirm()  # self.contract : wms_contract_type non défini
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertTrue(move.invoice_line_ids)
        self.assertFalse(move.invoice_line_ids.wms_invoice_rubric)
        # Le code reste posé même sans rubrique (INV-108 est indépendant de
        # INV-110).
        self.assertEqual(move.invoice_line_ids.wms_billing_code, "STO")

    def test_month_without_any_prestation_produces_no_invoice(self):
        """Cas limite — un mois SANS AUCUNE prestation ne doit produire
        aucune facture : pas de facture vide, pas de ligne anonyme.

        Un client tout juste enregistré, sans la moindre palette, expose ce
        risque le plus simplement : ``_generate_invoice_draft`` ne doit rien
        rendre plutôt que de rendre une facture sans substance.
        """
        empty_owner = self.env["res.partner"].create(
            {"name": "QA client sans prestation TASK-075"}
        )
        contract, line = self._create_storage_contract(
            self.company_data,
            empty_owner,
            self.product,
            "TASK-075 mois sans prestation",
            self.period_start,
        )
        move = self.env["contract.contract"]._generate_invoice_draft(
            contract, self.period_start, self.period_end
        )
        self.assertFalse(move, "aucune prestation ce mois-ci : aucune facture")
        self.assertFalse(
            self.env["account.move.line"].search(
                [("contract_line_id", "=", line.id)]
            ),
            "aucune ligne, même anonyme, ne doit subsister",
        )

    def test_contract_switching_mid_month_keeps_each_generated_line_traceable(self):
        """Cas limite — un contrat qui BASCULE de non forfaitaire à
        forfaitaire EN COURS DE MOIS.

        Limitation assumée, faute de pouvoir représenter le cas à la
        lettre : ``wms_contract_type`` est un champ du CONTRAT, pas un
        attribut versionné par période — au moment où
        ``_generate_invoice_draft``/``_manual_wms_invoice`` s'exécute pour
        une période donnée, une seule valeur est en vigueur, jamais deux
        régimes dans le même appel. Le test le plus fidèle au modèle actuel
        bascule donc le MÊME contrat ENTRE deux mois consécutifs (mai encore
        non forfaitaire, juin déjà forfaitaire) et vérifie que CHAQUE ligne,
        des deux factures, reste tracée par son propre contrat d'origine, sa
        propre période et son propre code — quel que soit le régime en
        vigueur au moment de sa génération.

        Régression verrouillée : ``wms_invoice_rubric`` se lisait sur l'état
        COURANT du contrat, si bien qu'une ligne de mai émise SANS rubrique
        réapparaissait en rubrique A après la bascule. Le régime est désormais
        figé sur la ligne à son émission (``wms_contract_type_at_issue``) et la
        rubrique ne bouge plus, comme ``wms_billing_code``, ``wms_period_*`` et
        ``wms_contract_origin_id`` (INV-110).
        """
        self._validate_and_confirm()  # self.contract : non forfaitaire (mai)
        may_move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        may_line = may_move.invoice_line_ids
        self.assertEqual(len(may_line), 1)
        self.assertEqual(may_line.wms_billing_code, "STO")
        self.assertEqual(may_line.wms_contract_origin_id, self.contract)
        self.assertEqual(may_line.wms_period_start, self.period_start)
        self.assertEqual(may_line.wms_period_end, self.period_end)
        self.assertFalse(may_line.wms_invoice_rubric)

        # Bascule : le MÊME contrat devient forfaitaire, un nouveau poste
        # Forfait apparaît pour le mois suivant (INV-106 : les deux champs
        # du référentiel contractuel accompagnent toujours le changement de régime).
        self.contract.write(
            {
                "wms_contract_type": "forfaitaire",
                "wms_forfait_monthly_amount": 5000.0,
                "wms_forfait_overrun_tariff": 220.0,
            }
        )
        forfait_line = self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.product.id,
                "name": "Forfait 3PL (bascule)",
                "qty_type": "wms_forfait",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 6, 1),
                # Posé explicitement : sur ce contrat déjà facturé en mai,
                # le calcul par défaut de la date de prochaine facture (basé
                # sur le cycle déjà entamé) tombait avant le début de cette
                # nouvelle ligne — ce test ne porte pas sur ce calcul.
                "recurring_next_date": datetime.date(2026, 6, 1),
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 5000.0,
                "forfait_threshold": 900.0,
                "rate_overflow": 220.0,
            }
        ).action_validate()

        june_start, june_end = datetime.date(2026, 6, 1), datetime.date(2026, 6, 30)
        june_move = _manual_wms_invoice(
            self.env,
            self.contract,
            [(forfait_line, 5000.0)],
            june_start,
            june_end,
        )
        june_line = june_move.invoice_line_ids
        self.assertEqual(len(june_line), 1)
        self.assertEqual(june_line.wms_contract_origin_id, self.contract)
        self.assertEqual(june_line.wms_period_start, june_start)
        self.assertEqual(june_line.wms_period_end, june_end)
        self.assertEqual(june_line.wms_billing_code, "STO")
        # Forfait consommé exactement (5000 == forfait_amount, aucun
        # dépassement) : couvert, rubrique A (même chiffrage que
        # test_forfait_line_without_overrun_is_rubric_a).
        self.assertEqual(june_line.wms_invoice_rubric, "A")

        # La ligne de mai, émise AVANT la bascule : la traçabilité (contrat
        # d'origine, période, rubrique) reste celle du moment de sa génération,
        # jamais recalculée après coup sur l'état courant du contrat.
        self.assertEqual(may_line.wms_contract_type_at_issue, "non_forfaitaire")
        self.assertEqual(june_line.wms_contract_type_at_issue, "forfaitaire")
        may_line.invalidate_recordset()
        self.assertFalse(
            may_line.wms_invoice_rubric,
            "Une ligne émise sous régime non forfaitaire ne gagne pas de "
            "rubrique parce que le contrat a basculé depuis (INV-110).",
        )
        self.assertEqual(may_line.wms_contract_origin_id, self.contract)
        self.assertEqual(may_line.wms_period_start, self.period_start)
        self.assertEqual(may_line.wms_period_end, self.period_end)
