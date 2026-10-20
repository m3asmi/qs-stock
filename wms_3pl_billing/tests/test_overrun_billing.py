# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-057 — Facturation du dépassement forfaitaire, côté
``wms_3pl_billing`` : la ligne de facture produite par
``contract.line._wms_forfait_overflow_episodes`` et la sécurité
transactionnelle de ``wms.overrun.episode.billed`` (INV-040).

Sauté si ``wms_forfait_overrun`` n'est pas installé (voir
``setUpClass`` ci-dessous) : ``wms_3pl_billing`` ne dépend pas de ce
module (dépendance inverse, TASK-056), donc ce fichier de tests doit
rester silencieux — pas en échec — sur une installation autonome. Le
calcul de repli (naïf, sans occupation) est couvert dans
``test_wms_3pl_billing.py`` (``_wms_forfait_overflow_legacy``).
"""

import datetime
from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import new_test_user

from .common_overrun_billing import TestWmsOverrunBillingBase


def _wms_category_vals(env):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


def _backfill_category_on_create(original_create):
    """Supply the required ONSSA category to products from Odoo's fixture."""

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


class TestOverrunBillingLine(TestWmsOverrunBillingBase):
    """Ligne de facture : volume soutenu × tarif mensuel complet, sans prorata."""

    def _flow045_link_observer(self):
        contract_model = type(self.env["contract.contract"])
        original_link = contract_model._wms_link_overrun_episode_invoice_lines
        observations = []

        def assert_created_before_link(model, invoice_move):
            candidates = self.Episode.search(
                [("contract_id", "=", self.contract.id), ("state", "=", "billable")]
            )
            self.assertTrue(invoice_move.exists())
            self.assertTrue(invoice_move.invoice_line_ids)
            self.assertFalse(candidates.filtered("billed"))
            self.assertFalse(candidates.mapped("invoice_line_id"))
            observations.append(invoice_move.id)
            return original_link(model, invoice_move)

        return contract_model, assert_created_before_link, observations

    def _assert_flow045_episode(self, episode, first_surplus, second_surplus):
        expected_union = first_surplus | second_surplus
        intersection = first_surplus & second_surplus
        self.assertEqual(episode.sustained_overrun, 200)
        self.assertEqual(len(expected_union), 300)
        self.assertEqual(set(episode.surplus_pallet_ids.ids), set(expected_union.ids))
        self.assertEqual(len(intersection), 100)
        expected_average = (100.0 + 200.0) / 2.0
        self.assertAlmostEqual(episode.surplus_avg_declared_value, expected_average)
        self.assertAlmostEqual(episode.surplus_declared_value, 200 * expected_average)
        for invalid_value in (
            sum(expected_union.mapped("declared_value")),
            200 * sum(expected_union.mapped("declared_value")) / len(expected_union),
            200 * sum(intersection.mapped("declared_value")) / len(intersection),
        ):
            self.assertNotAlmostEqual(episode.surplus_declared_value, invalid_value)

    def _assert_flow045_invoice(
        self, move, episode, forfait_line, forfait_amount, rate_overflow, observations
    ):
        # INV-110 : la ligne de dépassement se désigne par sa part, plus par
        # « celle dont la quantité dépasse le forfait ». Cette heuristique
        # servait à retrouver la ligne fusionnée ; elle ne trouvait plus rien
        # dès que le dépassement était inférieur au forfait lui-même.
        overflow_lines = move.invoice_line_ids.filtered(
            lambda line: (
                line.contract_line_id == forfait_line
                and line.wms_forfait_portion == "overrun"
            )
        )
        self.assertEqual(len(overflow_lines), 1)
        self.assertAlmostEqual(overflow_lines.quantity, 200 * rate_overflow)
        self.assertEqual(episode.invoice_line_id, overflow_lines)
        self.assertTrue(episode.billed)
        self.assertEqual(observations, [move.id])
        self.assertEqual(
            self.Episode.search_count([("invoice_line_id", "=", overflow_lines.id)]), 1
        )

    def _invoice_for_month(self, year, month, last_day):
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract,
            datetime.date(year, month, 1),
            datetime.date(year, month, last_day),
        )

    def _forfait_invoice_line(self, move):
        """Toutes les lignes issues de la ligne de contrat « Forfait ».

        Depuis INV-110 il y en a DEUX les mois de dépassement : le forfait
        (rubrique A) et son dépassement (rubrique B). Les tests qui visent
        l'une des deux passent par _forfait_overrun_line ; ceux qui visent
        le montant facturé passent par _forfait_total.
        """
        return move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_forfait"
        )

    def _forfait_overrun_line(self, move):
        """La ligne qui facture le dépassement — la pièce que l'épisode vise."""
        return move.invoice_line_ids.filtered(
            lambda line: line.wms_forfait_portion == "overrun"
        )

    def _forfait_total(self, move):
        """Montant total facturé au titre du forfait, parts confondues."""
        return sum(self._forfait_invoice_line(move).mapped("price_subtotal"))

    def _historical_billable_episode(self):
        return self.Episode.sudo().create(
            {
                "owner_id": self.owner.id,
                "contract_id": self.contract.id,
                "start_datetime": datetime.datetime(2026, 4, 1),
                "end_datetime": datetime.datetime(2026, 4, 4),
                "duration_hours": 72.0,
                "peak_overrun": 900,
                "sustained_overrun": 900,
                "state": "billable",
                "company_id": self.contract.company_id.id,
                "currency_id": self.contract.currency_id.id,
            }
        )

    def _other_company_forfait_contract(self):
        """Un contrat forfait d'une société en euros, dans sa devise : un
        contrat de facturation est toujours dans la devise de sa société."""
        other_data = self.setup_other_company(
            name="TASK-057 EUR Evidence Company",
            currency_id=self.env.ref("base.EUR").id,
        )
        company = other_data["company"]
        self.env.user.company_ids = [Command.link(company.id)]
        company.currency_id = self.env.ref("base.EUR")
        owner = self.env["res.partner"].create({"name": "TASK-057 EUR Owner"})
        owner.with_company(company).property_account_receivable_id = other_data[
            "default_account_receivable"
        ]
        self.billing_product.with_company(
            company
        ).property_account_income_id = other_data["default_account_revenue"]
        self.billing_product.taxes_id = [Command.clear()]
        eur = company.currency_id
        contract = self.env["contract.contract"].create(
            {
                "name": "TASK-057 EUR Contract in EUR Company",
                "partner_id": owner.id,
                "company_id": company.id,
                "currency_id": eur.id,
                "journal_id": other_data["default_journal_sale"].id,
                "date_start": datetime.date(2026, 5, 1),
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 5000.0,
                "forfait_threshold": 1000.0,
                "rate_overflow": 220.0,
            }
        ).action_validate()
        line = self._forfait_line(
            contract=contract, date_start=datetime.date(2026, 5, 1)
        )
        contract.action_wms_validate()
        return company, owner, contract, line, eur

    def test_sustained_overrun_billed_at_full_rate_no_proration(self):
        """FLOW-023/UAT-06 via _generate_invoice_draft (période courte, 10 jours)."""
        self._tariff(
            forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0
        )
        self._forfait_line(date_start=datetime.date(2026, 5, 1))
        start = datetime.datetime(2026, 5, 1, 0, 0, 0)
        counts = [0] * 24 + [200] * 144 + [0] * 72  # 6 jours de dépassement soutenu
        self._full_series(start, counts)
        period_start = datetime.date(2026, 5, 1)
        # période exprimée en dates : 10 jours couvrent bien les 240h ci-dessus
        period_end = datetime.date(2026, 5, 10)

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, period_start, period_end
        )
        self.assertTrue(move, "Une facture doit être créée")
        forfait_lines = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_forfait"
        )
        # INV-110 : le forfait et son dépassement sont deux prestations de
        # nature différente, donc deux lignes. Cette assertion portait
        # auparavant sur UNE ligne fusionnée (TASK-057) ; la fusion a été
        # abandonnée parce qu'elle faisait afficher zéro au sous-total A les
        # mois de dépassement, alors que le forfait était bien consommé, et
        # qu'une ligne unique ne peut énoncer le prix ni la quantité de
        # chacune des deux prestations.
        self.assertEqual(len(forfait_lines), 2)
        forfait_line = forfait_lines.filtered(
            lambda line: line.wms_forfait_portion == "forfait"
        )
        overrun_line = forfait_lines.filtered(
            lambda line: line.wms_forfait_portion == "overrun"
        )
        self.assertEqual((forfait_line.quantity, forfait_line.price_unit), (1.0, 5000.0))
        self.assertAlmostEqual(overrun_line.quantity, 200 * 220.0, places=2)
        # La rubrique A/B n'est PAS asserée ici : le contrat de cette suite
        # n'est pas de type « forfaitaire », et _compute_wms_invoice_rubric
        # laisse alors la rubrique vide à dessein. La classification est
        # couverte par test_billing_structure.py, dont la fixture l'est.
        # Le total facturé ne bouge pas : seule sa présentation change.
        expected_total = 5000.0 + 200 * 220.0
        self.assertAlmostEqual(
            sum(forfait_lines.mapped("price_subtotal")), expected_total, 2
        )

        episode = self.Episode.search(
            [("owner_id", "=", self.owner.id), ("contract_id", "=", self.contract.id)]
        )
        billable = episode.filtered(lambda e: e.state == "billable")
        self.assertEqual(len(billable), 1)
        self.assertTrue(
            billable.billed, "INV-040 : l'épisode facturable est marqué facturé"
        )
        # L'épisode est la preuve financière du dépassement : il pointe la
        # ligne qui le facture, jamais celle du forfait.
        self.assertEqual(billable.invoice_line_id, overrun_line)
        self.assertEqual(
            billable.sustained_overrun,
            200,
            "Aucun prorata (INV-036) : 200 positions au tarif plein, pas 200 × 6/30",
        )

    def test_flow_045_rotation_reaches_invoice_boundary_with_discriminating_values(
        self,
    ):
        forfait_amount = 1379.0
        rate_overflow = 17.5
        self._tariff(
            forfait_amount=forfait_amount,
            forfait_threshold=1000.0,
            rate_overflow=rate_overflow,
        )
        forfait_line = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        start = datetime.datetime(2026, 5, 1)
        first_surplus = self._create_evidence_pallets(200, 100.0, "FLOW045-A")
        rotated_in = self._create_evidence_pallets(100, 300.0, "FLOW045-B")
        second_surplus = first_surplus[100:] | rotated_in

        self._full_series(
            start,
            [200] * 30,
            surplus_value=20000.0,
            overrun_pallets=first_surplus,
        )
        self._full_series(
            start + timedelta(hours=30),
            [200] * 30,
            surplus_value=40000.0,
            overrun_pallets=second_surplus,
        )
        self._full_series(start + timedelta(hours=60), [0] * 12)

        contract_model, observer, observations = self._flow045_link_observer()
        with patch.object(
            contract_model, "_wms_link_overrun_episode_invoice_lines", observer
        ):
            move = self.env["contract.contract"]._generate_invoice_draft(
                self.contract,
                datetime.date(2026, 5, 1),
                datetime.date(2026, 5, 3),
            )

        episode = self.Episode.search(
            [("contract_id", "=", self.contract.id), ("state", "=", "billable")]
        )
        self.assertEqual(len(episode), 1)
        self._assert_flow045_episode(episode, first_surplus, second_surplus)
        self._assert_flow045_invoice(
            move, episode, forfait_line, forfait_amount, rate_overflow, observations
        )

    def test_tolerated_overrun_produces_no_extra_charge(self):
        """FLOW-024 : 10h de dépassement — aucune charge supplémentaire."""
        self._tariff(
            forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0
        )
        self._forfait_line(date_start=datetime.date(2026, 5, 1))
        start = datetime.datetime(2026, 5, 1, 0, 0, 0)
        counts = [500] * 10 + [0] * 14
        self._full_series(start, counts)

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 1)
        )
        self.assertTrue(move)
        forfait_lines = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_forfait"
        )
        self.assertAlmostEqual(forfait_lines.price_subtotal, 5000.0, places=2)

    def test_rate_overflow_not_configured_returns_forfait_amount_only(self):
        """A zero overflow rate leaves billable episodes reusable."""
        self._tariff(forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=0.0)
        self._forfait_line(date_start=datetime.date(2026, 5, 1))
        start = datetime.datetime(2026, 5, 1, 0, 0, 0)
        first_pallets = self._create_evidence_pallets(100, 100.0, "ZERO-A")
        second_pallets = self._create_evidence_pallets(100, 300.0, "ZERO-B")
        all_pallets = first_pallets | second_pallets
        self._full_series(
            start,
            [100] * 10,
            surplus_value=10000.0,
            overrun_pallets=first_pallets,
        )
        self._full_series(start + timedelta(hours=10), [0])
        self._full_series(
            start + timedelta(hours=11),
            [200] * 60,
            surplus_value=40000.0,
            overrun_pallets=all_pallets,
        )
        self._full_series(start + timedelta(hours=71), [0])

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
        )
        forfait_lines = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_forfait"
        )
        self.assertAlmostEqual(forfait_lines.price_subtotal, 5000.0, places=2)
        episodes = self.Episode.search(
            [("owner_id", "=", self.owner.id)], order="start_datetime"
        )
        self.assertEqual(len(episodes), 2)
        self.assertEqual(episodes.mapped("state"), ["tolerated", "billable"])
        self.assertEqual(episodes.mapped("peak_overrun"), [100, 200])
        self.assertEqual(episodes.mapped("sustained_overrun"), [100, 200])
        self.assertEqual(episodes[0].surplus_pallet_ids, first_pallets)
        self.assertEqual(episodes[1].surplus_pallet_ids, all_pallets)
        self.assertEqual(episodes.mapped("surplus_avg_declared_value"), [100.0, 200.0])
        self.assertEqual(episodes.mapped("surplus_declared_value"), [10000.0, 40000.0])
        self.assertEqual(episodes.mapped("currency_id"), self.contract.currency_id)
        self.assertEqual(episodes.mapped("company_id"), self.contract.company_id)
        self.assertFalse(
            episodes.filtered("billed"),
            "A zero rate must not freeze an episode as billed.",
        )
        self.assertFalse(episodes.mapped("invoice_line_id"))

    def test_second_active_forfait_line_is_rejected_on_create_and_write(self):
        first = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        with self.assertRaises(ValidationError):
            self._forfait_line(date_start=datetime.date(2026, 5, 1))

        ordinary_values = {
            "contract_id": self.contract.id,
            "product_id": self.billing_product.id,
            "name": "Unrelated fixed service",
            "qty_type": "fixed",
            "quantity": 1.0,
            "price_unit": 25.0,
            "recurring_rule_type": "monthly",
            "recurring_interval": 1,
            "date_start": datetime.date(2026, 5, 1),
        }
        ordinary_lines = self.env["contract.line"].create(
            [ordinary_values, ordinary_values | {"name": "Second fixed service"}]
        )
        unrelated = ordinary_lines[0]
        self.assertTrue(first)
        self.assertFalse(ordinary_lines.mapped("wms_active_forfait_contract_id"))
        self.assertEqual(
            self.env["contract.line"]._fields["wms_active_forfait_contract_id"].type,
            "many2one",
        )
        with self.assertRaises(ValidationError):
            unrelated.write({"qty_type": "wms_forfait"})
        first.write({"is_canceled": True})
        replacement = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        replacement.write({"is_canceled": True})
        final = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        self.assertTrue(final.wms_active_forfait_contract_id)
        with self.assertRaises(ValidationError):
            first.write({"is_canceled": False})

    def test_one_forfait_plus_unrelated_service_links_episode_once(self):
        self._tariff(rate_overflow=220.0)
        forfait_line = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.billing_product.id,
                "name": "Unrelated fixed service",
                "qty_type": "fixed",
                "quantity": 1.0,
                "price_unit": 25.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": datetime.date(2026, 5, 1),
            }
        )
        self._full_series(datetime.datetime(2026, 5, 1), [200] * 60 + [0] * 12)

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
        )
        forfait_lines = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == forfait_line
        )
        overflow_lines = forfait_lines.filtered(
            lambda line: line.wms_forfait_portion == "overrun"
        )
        episodes = self.Episode.search([("contract_id", "=", self.contract.id)])
        # Deux lignes depuis INV-110 (forfait + dépassement), un seul épisode,
        # rattaché à la ligne de dépassement.
        self.assertEqual(len(forfait_lines), 2)
        self.assertEqual(len(overflow_lines), 1)
        self.assertEqual(len(episodes), 1)
        self.assertTrue(episodes.billed)
        self.assertEqual(episodes.invoice_line_id, overflow_lines)

    def test_threshold_crossing_selects_only_the_declared_calendar_period(self):
        self._tariff(rate_overflow=220.0)
        self._forfait_line(date_start=datetime.date(2026, 4, 1))
        may_start = datetime.datetime(2026, 5, 1)
        june_start = datetime.datetime(2026, 6, 1)
        july_start = datetime.datetime(2026, 7, 1)
        may_hours = 31 * 24
        june_hours = 30 * 24
        july_hours = 31 * 24
        may_counts = [0] * may_hours
        may_counts[-24:] = [200] * 24
        june_counts = [200] * 25 + [0] * (june_hours - 25)
        self._full_series(may_start, may_counts)
        self._full_series(june_start, june_counts)
        self._full_series(july_start, [0] * july_hours)
        historical = self._historical_billable_episode()
        may_move = self._invoice_for_month(2026, 5, 31)
        june_move = self._invoice_for_month(2026, 6, 30)
        july_move = self._invoice_for_month(2026, 7, 31)
        crossing_episode = self.Episode.search(
            [
                ("contract_id", "=", self.contract.id),
                ("start_datetime", "=", datetime.datetime(2026, 5, 31)),
            ]
        )
        # Ce test porte sur le RATTACHEMENT d'une occupation au bon mois : le
        # montant facturé de chaque mois est donc lu parts confondues.
        self.assertEqual(self._forfait_total(may_move), 5000.0)
        self.assertEqual(self._forfait_total(june_move), 5000.0 + 200 * 220.0)
        self.assertEqual(self._forfait_total(july_move), 5000.0)
        # Seul juin dépasse : lui seul porte une seconde ligne.
        self.assertFalse(self._forfait_overrun_line(may_move))
        self.assertFalse(self._forfait_overrun_line(july_move))
        self.assertEqual(june_move.x_wms_period_start, datetime.date(2026, 6, 1))
        self.assertEqual(june_move.x_wms_period_end, datetime.date(2026, 6, 30))
        self.assertTrue(crossing_episode.billed)
        self.assertEqual(
            crossing_episode.invoice_line_id, self._forfait_overrun_line(june_move)
        )
        self.assertFalse(historical.billed)
        self.assertFalse(historical.invoice_line_id)

    def test_episode_and_invoice_keep_contract_company_currency_without_conversion(self):
        company, owner, contract, line, eur = self._other_company_forfait_contract()
        self._full_series(
            datetime.datetime(2026, 5, 1),
            [200] * 60 + [0] * 12,
            owner=owner,
            contract=contract,
            surplus_value=20000.0,
        )

        move = self.env["contract.contract"]._generate_invoice_draft(
            contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
        )
        invoice_lines = move.invoice_line_ids.filtered(
            lambda item: item.contract_line_id == line
        )
        episode = self.Episode.search([("contract_id", "=", contract.id)])
        self.assertEqual(company.currency_id, self.env.ref("base.EUR"))
        self.assertEqual(contract.currency_id, eur)
        self.assertEqual(episode.currency_id, eur)
        self.assertEqual(move.currency_id, eur)
        # Les deux parts (forfait, dépassement) sont dans la devise du contrat,
        # celle de sa société : la scission de INV-110 ne réintroduit aucune
        # conversion.
        self.assertEqual(invoice_lines.mapped("currency_id"), eur)
        self.assertEqual(episode.surplus_avg_declared_value, 100.0)
        self.assertEqual(episode.surplus_declared_value, 20000.0)
        self.assertEqual(
            sum(invoice_lines.mapped("price_subtotal")) - 5000.0, 200 * 220.0
        )

    def test_gap_in_series_defers_the_overrun_instead_of_wrong_invoice(self):
        """FLOW-023, chemin d'erreur : un trou dans la série ne facture jamais
        un épisode raccourci. Décision du 11 octobre 2026 : la facture part
        avec le forfait seul, et le dépassement du mois est reporté."""
        self._tariff(
            forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0
        )
        self._forfait_line(date_start=datetime.date(2026, 5, 1))
        start = datetime.datetime(2026, 5, 1, 0, 0, 0)
        counts = [0] * 24 + [200] * 144 + [0] * 72
        series = self._full_series(start, counts)
        series.filtered(
            lambda r: r.record_datetime == start + timedelta(hours=50)
        ).unlink()

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 10)
        )

        self.assertEqual(self._forfait_total(move), 5000.0)
        self.assertFalse(self._forfait_overrun_line(move))
        self.assertFalse(self.Episode.search([("contract_id", "=", self.contract.id)]))
        self.assertTrue(
            self.env["wms.overrun.deferral"].search(
                [("contract_id", "=", self.contract.id), ("state", "=", "open")]
            )
        )

    def test_linked_draft_invoice_cannot_be_deleted_or_stripped_but_cancels(self):
        self._tariff(
            forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0
        )
        self._forfait_line(date_start=datetime.date(2026, 5, 1))
        start = datetime.datetime(2026, 5, 1)
        self._full_series(start, [200] * 60 + [0] * 12)
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
        )
        # La ligne-preuve est celle du dépassement (INV-110).
        linked_line = self._forfait_overrun_line(move)
        episodes = self.Episode.search([("invoice_line_id", "=", linked_line.id)])
        self.assertTrue(episodes)
        with self.assertRaises(UserError):
            move.unlink()
        with self.assertRaises(UserError):
            linked_line.unlink()

        # Never posted: the cancellation gives the episodes back to the
        # month-end billing; the cancelled invoice does not come back.
        move.button_cancel()
        self.assertEqual(move.state, "cancel")
        self.assertEqual(episodes.mapped("billed"), [False] * len(episodes))
        self.assertFalse(episodes.invoice_line_id)
        accountant = new_test_user(
            self.env,
            login="overrun_release_accountant",
            groups="base.group_user,account.group_account_manager",
            company_id=self.env.company.id,
        )
        with self.assertRaisesRegex(UserError, "cannot come back"):
            move.with_user(accountant).button_draft()
        self.assertEqual(move.state, "cancel")

    def test_cancelled_draft_overrun_is_rebuilt_once_with_the_same_amounts(self):
        move, linked_line = self._evidence_linked_overrun_move()
        episodes = self.Episode.search([("invoice_line_id", "=", linked_line.id)])
        billed = sorted(
            (line.wms_forfait_portion, line.quantity, line.price_unit)
            for line in move.invoice_line_ids
        )

        move.button_cancel()
        rebuilt = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
        )

        self.assertEqual(
            sorted(
                (line.wms_forfait_portion, line.quantity, line.price_unit)
                for line in rebuilt.invoice_line_ids
            ),
            billed,
        )
        self.assertEqual(episodes.invoice_line_id, self._forfait_overrun_line(rebuilt))
        self.assertEqual(episodes.mapped("billed"), [True] * len(episodes))
        with self.assertRaises(ValidationError):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
            )

    def test_linked_invoice_and_line_financial_identity_cannot_be_written(self):
        move, linked_line = self._evidence_linked_overrun_move()
        other_partner = self.env["res.partner"].create(
            {"name": "Other billing partner"}
        )
        other_move = self.env["account.move"].create(
            {"move_type": "out_invoice", "partner_id": other_partner.id}
        )
        other_product = self.product_b
        move_mutations = {
            "x_wms_contract_id": False,
            "x_wms_period_start": datetime.date(2026, 4, 1),
            "x_wms_period_end": datetime.date(2026, 4, 30),
            "company_id": self.env.company.id,
            "partner_id": other_partner.id,
            "currency_id": self.env.ref("base.EUR").id,
            "journal_id": move.journal_id.id,
            "move_type": "entry",
            "invoice_date": datetime.date(2026, 5, 2),
            "date": datetime.date(2026, 5, 2),
            "invoice_payment_term_id": move.invoice_payment_term_id.id,
        }
        line_mutations = {
            "name": "Altered evidence label",
            "display_type": linked_line.display_type,
            "quantity": linked_line.quantity + 1,
            "price_unit": linked_line.price_unit + 1,
            "discount": 10.0,
            "product_id": other_product.id,
            "product_uom_id": linked_line.product_uom_id.id,
            "account_id": linked_line.account_id.id,
            "tax_ids": [(5, 0, 0)],
            "tax_tag_ids": [(5, 0, 0)],
            "contract_line_id": False,
            "date": datetime.date(2026, 5, 2),
            "analytic_distribution": {},
            "move_id": other_move.id,
        }
        self._assert_financial_mutations_rejected(move, move_mutations, "move")
        self._assert_financial_mutations_rejected(linked_line, line_mutations, "line")
        move.message_post(body="Non-financial chatter remains allowed")
        self.assertEqual(move.state, "draft")
        self.assertTrue(
            self.Episode.search([("invoice_line_id", "=", linked_line.id)]).billed
        )

    def test_evidence_move_rejects_direct_and_x2many_line_creation(self):
        move, linked_line = self._evidence_linked_overrun_move()
        new_line_vals = {
            "name": "Direct evidence bypass",
            "display_type": "product",
            "product_id": self.product_b.id,
            "account_id": linked_line.account_id.id,
            "quantity": 1.0,
            "price_unit": 1.0,
        }

        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            self.env["account.move.line"].create({**new_line_vals, "move_id": move.id})
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            move.write({"invoice_line_ids": [Command.create(new_line_vals)]})

    def test_evidence_move_protects_siblings_amounts_and_line_reassignment(self):
        move, linked_line = self._evidence_linked_overrun_move()
        sibling_line = (move.line_ids - linked_line)[:1]
        self.assertTrue(sibling_line, "A draft invoice must include a term/tax sibling")
        other_move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.owner.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Unprotected source line",
                            "product_id": self.product_b.id,
                            "quantity": 1.0,
                            "price_unit": 1.0,
                        }
                    )
                ],
            }
        )
        inbound_line = other_move.invoice_line_ids

        for field_name, value in {
            "balance": sibling_line.balance + 1,
            "amount_currency": sibling_line.amount_currency + 1,
            "debit": sibling_line.debit + 1,
            "credit": sibling_line.credit + 1,
            "currency_id": move.currency_id.id,
            "partner_id": self.owner.id,
            "date_maturity": datetime.date(2026, 6, 30),
        }.items():
            with (
                self.subTest(field=field_name),
                self.assertRaisesRegex(UserError, "immutable financial evidence"),
            ):
                sibling_line.write({field_name: value})

        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            linked_line.write({"move_id": other_move.id})
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            inbound_line.write({"move_id": move.id})

    def test_evidence_move_rejects_direct_state_and_validation_state_writes(self):
        move, _linked_line = self._evidence_linked_overrun_move()

        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            move.write({"state": "posted"})
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            move.write({"x_wms_validation_state": "invoiced"})
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            move.with_context(
                _wms_evidence_write_capability="caller-controlled-value"
            ).write({"x_wms_validation_state": "invoiced"})
        with self.assertRaises(UserError):
            move.button_draft()

    def test_authorized_validation_and_posting_keep_odoo_recompute_working(self):
        move, linked_line = self._evidence_linked_overrun_move()

        move.action_wms_invoice_validate()
        self.assertEqual(move.x_wms_validation_state, "validated")
        move.action_wms_invoice_confirm()
        self.assertEqual(move.x_wms_validation_state, "invoiced")

        self.assertEqual(move.state, "posted")
        self.assertTrue(move.line_ids - linked_line)
        self.assertTrue(
            self.Episode.search([("invoice_line_id", "=", linked_line.id)]).billed
        )
        with self.assertRaisesRegex(UserError, "immutable financial evidence"):
            linked_line.write({"amount_currency": linked_line.amount_currency + 1})

    def test_consecutive_contract_invoices_use_only_their_own_occupancy(self):
        self._tariff(
            forfait_amount=5000.0,
            forfait_threshold=1000.0,
            rate_overflow=220.0,
        )
        first_line = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        first_line.date_end = datetime.date(2026, 5, 3)
        self.contract.date_end = datetime.date(2026, 5, 3)
        self.contract.wms_date_end = datetime.date(2026, 5, 3)

        second_contract = self._renewed_forfait_contract()
        first_start = datetime.datetime(2026, 5, 1)
        second_start = datetime.datetime(2026, 5, 4)
        self._full_series(first_start, [100] * 72, contract=self.contract)
        self._full_series(second_start, [300] * 72, contract=second_contract)
        first_move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 31)
        )
        second_move = self.env["contract.contract"]._generate_invoice_draft(
            second_contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 31)
        )

        # Montant total de chaque facture, parts confondues (INV-110) : ce test
        # vérifie qu'aucune occupation ne déborde d'un contrat sur l'autre. Le
        # montant du forfait n'est facturé qu'une fois, par le dernier contrat
        # du mois (décision du 11 octobre 2026) ; chacun facture son dépassement.
        self.assertAlmostEqual(self._forfait_total(first_move), 100 * 220.0)
        self.assertAlmostEqual(self._forfait_total(second_move), 7000.0 + 300 * 330.0)
        self.assertEqual(
            self.Episode.search(
                [("invoice_line_id", "in", first_move.invoice_line_ids.ids)]
            ).contract_id,
            self.contract,
        )
        self.assertEqual(
            self.Episode.search(
                [("invoice_line_id", "in", second_move.invoice_line_ids.ids)]
            ).contract_id,
            second_contract,
        )
