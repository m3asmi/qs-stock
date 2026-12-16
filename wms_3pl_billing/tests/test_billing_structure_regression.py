# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-075 — FLOW-075 : aucun montant ne bouge.

Rejoue, après l'ajout des champs de présentation (wms_billing_code,
wms_contract_origin_id, wms_period_start/end, wms_invoice_rubric sur
account.move.line), les mêmes scénarios de calcul déjà couverts par
test_invoice_generation.py / test_wms_3pl_billing.py, avec les mêmes
montants attendus, formule pour formule. Tout écart ici est un défaut de
cette tâche (voir « La frontière que cette tâche ne franchit pas » du
dossier), jamais un effet attendu.
"""
import datetime

from odoo import Command
from odoo.tests import tagged

from odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot import (
    with_snapshot_creation_capability,
)

from .common_invoice_generation import TestWmsInvoiceGenerationBase
from .test_contract_rate_and_amount_lines import write_legacy_price


@tagged("post_install", "-at_install")
class TestWmsBillingAmountsUnchanged(TestWmsInvoiceGenerationBase):
    """FLOW-075 — jeu de contrats de référence, comparé au centime."""

    def test_storage_only_invoice_amount_unchanged(self):
        """Même scénario que test_invoice_generation.py :
        21 palettes (rule-of-23, aucune entrée tardive) × 10 DH = 210 DH."""
        self._validate_and_confirm()
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertEqual(len(move.invoice_line_ids), 1)
        self.assertAlmostEqual(move.invoice_line_ids.quantity, 21.0, places=2)
        self.assertAlmostEqual(move.invoice_line_ids.price_unit, 10.0, places=2)
        self.assertAlmostEqual(move.amount_untaxed, 210.0, places=2)
        # Les nouveaux champs coexistent sans influer sur le montant.
        self.assertEqual(move.invoice_line_ids.wms_billing_code, "STO")

    def test_storage_and_handling_combined_amount_unchanged(self):
        """Entreposage (21 palettes × 10 DH = 210) + manutention (réception
        de 5 palettes × 20 DH = 100) sur le même contrat : 310 DH HT, formule
        et montants identiques à ceux produits avant cette tâche."""
        self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "handling",
                "rate_handling_in": 20.0,
                "rate_handling_out": 20.0,
            }
        ).action_validate()
        handling_line = self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.product.id,
                "name": "Handling May 2026",
                "qty_type": "wms_handling",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        done_at = datetime.datetime(2026, 5, 10, 12, 0, 0)
        self._create_done_picking(
            self.env.company,
            self.owner,
            5.0,
            done_at,
            picking_code="incoming",
            product=self.product,
            # Manutention à la palette (décision du 11 octobre 2026) : les
            # 5 unités arrivent sur 5 palettes, d'où 5 × 20 = 100.
            pallet_count=5,
        )
        self._validate_and_confirm()

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

        self.assertEqual(len(move.invoice_line_ids), 2)
        storage_line = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.contract_line_id.qty_type == "wms_storage"
        )
        handling_inv_line = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.contract_line_id == handling_line
        )
        self.assertAlmostEqual(storage_line.quantity, 21.0, places=2)
        self.assertAlmostEqual(handling_inv_line.quantity, 100.0, places=2)
        self.assertAlmostEqual(move.amount_untaxed, 310.0, places=2)
        # Traçabilité posée par cette tâche, montant inchangé.
        self.assertEqual(storage_line.wms_billing_code, "STO")
        self.assertEqual(handling_inv_line.wms_billing_code, "HAND")

    def _forfait_invoice(self, price_unit=1.0, pallets=950.0):
        """Facture de mai d'un contrat forfaitaire : forfait 5000, seuil 900,
        dépassement 220 la palette, ``pallets`` au relevé de fin de mois."""
        # Owner dédié : wms.stock.snapshot se recherche par (owner, date),
        # jamais par contrat — un owner partagé avec self.contract
        # additionnerait les deux instantanés (21 + 950), faussant le test.
        overrun_owner = self.env["res.partner"].create(
            {"name": "QA Regression Forfait Owner"}
        )
        contract = self.env["contract.contract"].create(
            {
                "name": "QA Regression Forfait",
                "partner_id": overrun_owner.id,
                "company_id": self.env.company.id,
                "wms_contract_type": "forfaitaire",
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 5000.0,
                "forfait_threshold": 900.0,
                "rate_overflow": 220.0,
            }
        ).action_validate()
        forfait_line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "Forfait 3PL",
                "qty_type": "wms_forfait",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        contract.action_wms_validate()
        if price_unit != 1.0:
            # Un contrat approuvé avant la règle du prix 1 : l'approbation
            # refuse désormais un autre prix.
            write_legacy_price(forfait_line, price_unit)
        if pallets:
            with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
                {
                    "date": self.period_end,
                    "owner_id": overrun_owner.id,
                    "location_id": self.internal_loc.id,
                    "product_id": self.product.id,
                    "qty": pallets,
                    "snapshot_type": "monthly",
                    "company_id": self.env.company.id,
                }
            )

        if "wms.overrun.episode" in self.env:
            # Le contrat, sans date de début, couvre le mois : sa série
            # d'occupation doit être complète, comme le relevé horaire l'aurait
            # produite.
            self.env["wms.occupancy.record"].sudo().action_backfill_occupancy(
                datetime.datetime.combine(self.period_start, datetime.time(0)),
                datetime.datetime.combine(self.period_end, datetime.time(23)),
                owner_ids=[overrun_owner.id],
            )
        move = self.env["contract.contract"]._generate_invoice_draft(
            contract, self.period_start, self.period_end
        )
        self.assertEqual(move.invoice_line_ids.contract_line_id, forfait_line)
        return move

    def test_forfait_line_reads_one_times_its_amount(self):
        """Le forfait se lit « 1 × 5000 », et non « 5000 × 1 » : seul ce couple
        change, sous-total, taxes et total restent ceux de l'ancien couple au
        centime. Une ligne enregistrée avant la règle du prix 1 avec un autre
        prix multiplie le forfait, comme avant."""
        for price_unit, amount in ((1.0, 5000.0), (2.0, 10000.0)):
            with self.subTest(price_unit=price_unit):
                move = self._forfait_invoice(price_unit=price_unit, pallets=0.0)
                line = move.invoice_line_ids
                self.assertEqual(line.wms_forfait_portion, "forfait")
                self.assertEqual((line.quantity, line.price_unit), (1.0, amount))
                self.assertAlmostEqual(line.price_subtotal, amount, places=2)
                self.assertTrue(line.tax_ids, "the comparison covers taxes")
                self._assert_former_amounts(move, 5000.0, price_unit)

    def test_forfait_with_a_fixed_tax_keeps_its_former_pair(self):
        """A fixed tax is charged per unit of quantity: « 1 × 5000 » would
        charge it once instead of 5000 times. Alone or inside a group, the
        forfait line keeps « 5000 × 1 » and the amounts it had."""
        fixed = self.env["account.tax"].create(
            {
                "name": "Fixed 3 per unit",
                "amount_type": "fixed",
                "amount": 3.0,
                "type_tax_use": "sale",
            }
        )
        group = self.env["account.tax"].create(
            {
                "name": "Group with a fixed tax",
                "amount_type": "group",
                "type_tax_use": "sale",
                "children_tax_ids": [Command.set(fixed.ids)],
            }
        )
        for taxes in (fixed, group):
            with self.subTest(tax=taxes.name):
                self.product.taxes_id = [Command.set(taxes.ids)]
                move = self._forfait_invoice(pallets=0.0)
                line = move.invoice_line_ids
                self.assertEqual(line.tax_ids, taxes)
                self.assertEqual((line.quantity, line.price_unit), (5000.0, 1.0))
                self.assertAlmostEqual(move.amount_tax, 15000.0, places=2)
                self._assert_former_amounts(move, 5000.0, 1.0)

    def _assert_former_amounts(self, move, quantity, price_unit):
        """``move`` has the amounts of the same line with the former pair:
        quantity = the forfait amount, the contract line's unit price."""
        line = move.invoice_line_ids
        former = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": move.partner_id.id,
                "invoice_date": move.invoice_date,
                "currency_id": move.currency_id.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": line.product_id.id,
                            "name": line.name,
                            "quantity": quantity,
                            "price_unit": price_unit,
                            "account_id": line.account_id.id,
                            "tax_ids": [Command.set(line.tax_ids.ids)],
                        }
                    )
                ],
            }
        )
        for field_name in ("amount_untaxed", "amount_tax", "amount_total"):
            self.assertEqual(
                move.currency_id.compare_amounts(move[field_name], former[field_name]),
                0,
                field_name,
            )

    def test_forfait_legacy_overflow_amount_unchanged(self):
        """Repli historique (TASK-057, sans wms_forfait_overrun) : 950
        palettes, seuil 900 → 5000 (forfait) + 50 × 220 (dépassement) =
        16000 DH — même formule, même total qu'avant cette tâche."""
        move = self._forfait_invoice()

        # Le montant attendu depend du module installe, et cette dependance
        # est anterieure a TASK-075 :
        #   - seul, wms_3pl_billing applique le debordement legacy du
        #     wms.tariff.config -> 5000 + (950 - 900) * 220 = 16000 ;
        #   - avec wms_forfait_overrun, le mecanisme par episodes de TASK-057
        #     supplante ce rate_overflow et facture le depassement a part, la
        #     ligne de forfait ne portant plus que les 5000 du forfait.
        # Figer 16000 sans condition ferait echouer ce test des que la suite
        # complete est installee, en laissant croire a une regression de
        # montant alors que TASK-075 ne touche aucun calcul.
        legacy_overflow = "wms.overrun.episode" not in self.env
        expected = 16000.0 if legacy_overflow else 5000.0

        # Le TOTAL est ce que ce test garde : il ne bouge pas. Depuis INV-110,
        # sa REPARTITION change — le forfait et son depassement sont deux
        # lignes, la premiere en rubrique A, la seconde en B. En regime
        # legacy il y a donc deux lignes (5000 + 11000) ; sans depassement,
        # une seule.
        self.assertAlmostEqual(move.amount_untaxed, expected, places=2)
        self.assertAlmostEqual(
            sum(move.invoice_line_ids.mapped("price_subtotal")), expected, places=2
        )
        self.assertEqual(set(move.invoice_line_ids.mapped("wms_billing_code")), {"STO"})

        forfait_part = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.wms_forfait_portion == "forfait"
        )
        overrun_part = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.wms_forfait_portion == "overrun"
        )
        self.assertEqual((forfait_part.quantity, forfait_part.price_unit), (1.0, 5000.0))
        self.assertEqual(forfait_part.wms_invoice_rubric, "A")
        if legacy_overflow:
            self.assertEqual(len(move.invoice_line_ids), 2)
            self.assertAlmostEqual(overrun_part.quantity, 11000.0, places=2)
            self.assertEqual(overrun_part.wms_invoice_rubric, "B")
        else:
            self.assertEqual(len(move.invoice_line_ids), 1)
            self.assertFalse(overrun_part)
