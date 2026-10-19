# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""La facturation de fin de mois respecte les dates du contrat (décision du
11 octobre 2026).

Les bornes sont ``wms_date_start`` / ``wms_date_end`` ; une résiliation
(``contract_termination``) les raccourcit. Un client a au plus un contrat de
facturation actif par société sur une même période. Dans un mois partiel, les
événements (manutention, couverture, prestations, dépassement) sont bornés aux
jours couverts ; l'entreposage et le forfait se facturent au mois entier, par
le dernier contrat qui couvre le mois.
"""

import datetime
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase

RATE_IN = 15.0
RATE_STORAGE = 10.0
FORFAIT = 5000.0
OCA_START = datetime.date(2025, 1, 1)


@tagged("post_install", "-at_install")
class TestContractDates(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Contract = cls.env["contract.contract"]
        cls.month_start, cls.month_end = cls.Contract._wms_billing_period()

    # ── fixtures ────────────────────────────────────────────────────────

    def _day(self, day):
        return self.month_start + datetime.timedelta(days=day - 1)

    def _at(self, day):
        return datetime.datetime.combine(self._day(day), datetime.time(12))

    def _client(self, name="Dated client"):
        return self.env["res.partner"].create({"name": name})

    def _contract(self, partner, name, start=None, end=None, kinds=("wms_handling",)):
        """Un contrat validé ; ``kinds`` dit ses lignes de facturation."""
        contract = self.Contract.create(
            {
                "name": name,
                "partner_id": partner.id,
                "company_id": self.env.company.id,
                "date_start": OCA_START,
                "wms_date_start": start,
                "wms_date_end": end,
            }
        )
        tariffs = {
            "wms_handling": {
                "tariff_model": "handling",
                "rate_handling_in": RATE_IN,
                "rate_handling_out": 25.0,
            },
            "wms_storage": {"tariff_model": "storage", "rate_storage": RATE_STORAGE},
            "wms_forfait": {
                "tariff_model": "forfait",
                "forfait_amount": FORFAIT,
                "forfait_threshold": 100.0,
                "rate_overflow": 220.0,
            },
        }
        for kind in kinds:
            self.env["wms.tariff.config"].create(
                {"contract_id": contract.id, **tariffs[kind]}
            ).action_validate()
        self.env["contract.line"].create(
            [
                {
                    "contract_id": contract.id,
                    "product_id": self.product.id,
                    "name": kind,
                    "qty_type": kind,
                    "price_unit": RATE_STORAGE if kind == "wms_storage" else 1.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": OCA_START,
                }
                for kind in kinds
            ]
        )
        contract.action_wms_validate()
        return contract

    def _reception(self, partner, day):
        """Une réception faite d'une palette, ce jour-là du mois facturé."""
        return self._create_done_picking(
            self.env.company,
            partner,
            1.0,
            self._at(day),
            picking_code="incoming",
            pallet_count=1,
        )

    def _invoice(self, contract):
        return self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", contract.id),
                ("x_wms_period_start", "=", self.month_start),
                ("state", "!=", "cancel"),
            ]
        )

    def _billed(self, move, kind, field_name="quantity"):
        """Quantité facturée par ``move`` pour ses lignes de type ``kind``
        (``field_name="price_subtotal"`` : son montant hors taxes)."""
        return sum(
            move.invoice_line_ids.filtered(
                lambda line: line.contract_line_id.qty_type == kind
            ).mapped(field_name)
        )

    # ── critère 1 : contrat terminé avant le mois ────────────────────────

    def test_contract_ended_before_the_month_is_not_invoiced(self):
        partner = self._client()
        contract = self._contract(
            partner,
            "Ended last month",
            start=datetime.date(2026, 1, 1),
            end=self.month_start - datetime.timedelta(days=1),
        )
        self._reception(partner, 5)
        self.Contract.action_wms_billing_month_end()
        self.assertFalse(self._invoice(contract))
        self.assertFalse(
            self.Contract._generate_invoice_draft(
                contract, self.month_start, self.month_end
            )
        )

    def test_forfait_line_without_tariff_is_refused_not_billed_zero(self):
        """Sans tarif forfait validé, le contrat est en erreur, pas facturé à
        zéro ; les autres contrats de la fin de mois sont facturés."""
        partner = self._client("Forfait sans tarif")
        contract = self._contract(partner, "Forfait without tariff")
        self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "wms_forfait",
                "qty_type": "wms_forfait",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": OCA_START,
            }
        )
        other_partner = self._client("Billed client")
        other = self._contract(other_partner, "Billed normally")
        self._reception(partner, 5)
        self._reception(other_partner, 5)

        result = self.Contract.action_wms_billing_month_end()

        self.assertFalse(self._invoice(contract))
        self.assertEqual(len(self._invoice(other)), 1)
        self.assertGreaterEqual(result["error_count"], 1)
        with self.assertRaisesRegex(UserError, "no validated forfait tariff"):
            self.Contract._generate_invoice_draft(
                contract, self.month_start, self.month_end
            )

    def test_contract_starting_after_the_month_is_not_invoiced(self):
        partner = self._client()
        contract = self._contract(
            partner,
            "Starts next month",
            start=self.month_end + datetime.timedelta(days=1),
        )
        self._reception(partner, 5)
        self.Contract.action_wms_billing_month_end()
        self.assertFalse(self._invoice(contract))

    # ── critère 2 : contrat commencé en cours de mois ────────────────────

    def test_contract_starting_on_the_tenth_bills_events_from_the_tenth(self):
        partner = self._client()
        contract = self._contract(partner, "Starts on the 10th", start=self._day(10))
        self._reception(partner, 5)
        self._reception(partner, 12)
        self.Contract.action_wms_billing_month_end()
        move = self._invoice(contract)
        self.assertEqual(len(move), 1)
        self.assertEqual(self._billed(move, "wms_handling"), RATE_IN)
        # La période de la facture reste le mois civil entier.
        self.assertEqual(move.x_wms_period_end, self.month_end)

    # ── critère 3 : un seul contrat de facturation actif ─────────────────

    def test_overlapping_billing_contract_is_refused(self):
        partner = self._client()
        first = self._contract(partner, "First", start=datetime.date(2026, 1, 1))
        with self.assertRaisesRegex(ValidationError, first.name):
            self._contract(partner, "Second", start=self._day(16))

    def test_successive_contracts_are_allowed(self):
        partner = self._client()
        self._contract(partner, "First", end=self._day(15))
        second = self._contract(partner, "Second", start=self._day(16))
        self.assertTrue(second.active)

    def test_contract_without_billing_line_or_tariff_is_not_counted(self):
        partner = self._client()
        self._contract(partner, "First", start=datetime.date(2026, 1, 1))
        plain = self.Contract.create(
            {"name": "Plain", "partner_id": partner.id, "date_start": OCA_START}
        )
        self.assertTrue(plain.active)

    def test_unarchiving_into_overlap_is_refused(self):
        partner = self._client()
        first = self._contract(partner, "First", start=datetime.date(2026, 1, 1))
        first.action_archive()
        self._contract(partner, "Replacement", start=self._day(1))
        with self.assertRaisesRegex(ValidationError, "Replacement"):
            first.action_unarchive()

    def test_renewal_into_overlap_is_refused(self):
        partner = self._client()
        first = self._contract(
            partner,
            "Renewable",
            start=datetime.date(2026, 1, 1),
            end=datetime.date(2026, 6, 30),
        )
        first.wms_tacit_renewal = True
        self._contract(
            partner,
            "Next",
            start=datetime.date(2026, 7, 1),
            end=datetime.date(2026, 12, 31),
        )
        with self.assertRaisesRegex(ValidationError, "Next"):
            first.action_wms_apply_tacit_renewal()
        self.assertEqual(first.wms_date_end, datetime.date(2026, 6, 30))

    def test_tariff_created_or_moved_onto_overlapping_contract_is_refused(self):
        partner = self._client()
        first, second = self.Contract.create(
            [
                {"name": name, "partner_id": partner.id, "date_start": OCA_START}
                for name in ("Plain first", "Plain second")
            ]
        )
        elsewhere = self.Contract.create(
            {"name": "Other client", "partner_id": self._client().id, "date_start": OCA_START}
        )
        tariff = {"tariff_model": "storage", "rate_storage": RATE_STORAGE}
        self.env["wms.tariff.config"].create({"contract_id": first.id, **tariff})
        with self.assertRaisesRegex(ValidationError, "Plain first"):
            self.env["wms.tariff.config"].create({"contract_id": second.id, **tariff})
        moved = self.env["wms.tariff.config"].create(
            {"contract_id": elsewhere.id, **tariff}
        )
        with self.assertRaisesRegex(ValidationError, "Plain first"):
            moved.contract_id = second

    def test_service_only_contract_is_billed_at_month_end(self):
        partner = self._client()
        contract = self.Contract.create(
            {"name": "Services only", "partner_id": partner.id, "date_start": OCA_START}
        )
        catalog = self.env["wms.service.catalog"].create(
            {"code": "QA_DATES_FILM", "name": "Filmage dates"}
        )
        self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "Filmage",
                "qty_type": "wms_service",
                "wms_service_catalog_id": catalog.id,
                "price_unit": 10.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": OCA_START,
            }
        )
        contract.action_wms_validate()
        self.env["wms.service.event"].create(
            {
                "catalog_id": catalog.id,
                "contract_id": contract.id,
                "date": self._day(12),
                "quantity": 3.0,
            }
        )
        self.Contract.action_wms_billing_month_end()
        self.assertEqual(self._billed(self._invoice(contract), "wms_service"), 3.0)

    # ── critère 4 : deux contrats successifs dans le mois ────────────────

    def test_successive_contracts_in_one_month_bill_storage_and_forfait_once(self):
        partner = self._client()
        kinds = ("wms_handling", "wms_storage", "wms_forfait")
        first = self._contract(partner, "Until the 15th", end=self._day(15), kinds=kinds)
        later = self._contract(partner, "From the 16th", start=self._day(16), kinds=kinds)
        # Trois palettes présentes au 1er du mois : l'assiette d'entreposage.
        self._wms_pallets(
            3,
            owner=partner,
            received_on=datetime.datetime.combine(
                self.month_start - datetime.timedelta(days=20), datetime.time(9)
            ),
        )
        self._reception(partner, 5)
        self._reception(partner, 20)
        line_class = type(self.env["contract.line"])
        # Le dépassement n'est pas l'objet de ce test : aucun.
        with patch.object(line_class, "_wms_forfait_overflow", return_value=0.0):
            moves = {
                contract: self.Contract._generate_invoice_draft(
                    contract, self.month_start, self.month_end
                )
                for contract in (first, later)
            }
        self.assertEqual(self._billed(moves[first], "wms_handling"), RATE_IN)
        self.assertEqual(self._billed(moves[first], "wms_storage"), 0.0)
        self.assertEqual(
            self._billed(moves[first], "wms_forfait", "price_subtotal"), 0.0
        )
        self.assertEqual(self._billed(moves[later], "wms_handling"), RATE_IN)
        self.assertEqual(self._billed(moves[later], "wms_storage"), 3.0)
        self.assertEqual(
            self._billed(moves[later], "wms_forfait", "price_subtotal"), FORFAIT
        )
        self.assertEqual(
            sum(move.amount_untaxed for move in moves.values()),
            2 * RATE_IN + 3 * RATE_STORAGE + FORFAIT,
        )

    # ── critère 5 : résiliation ──────────────────────────────────────────

    def test_terminate_date_ends_the_billing_bounds(self):
        """La règle, vérifiée sans dépendre de ``contract_termination``."""

        class Terminated:
            _fields = {"is_terminated": None, "terminate_date": None}
            is_terminated = True

            def __init__(self, start, end, terminate_date):
                self.wms_date_start = start
                self.wms_date_end = end
                self.terminate_date = terminate_date

        jan, jun, dec = (datetime.date(2026, m, d) for m, d in ((1, 1), (6, 30), (12, 31)))
        bounds = self.Contract._wms_billing_bounds
        self.assertEqual(bounds(Terminated(jan, dec, jun)), (jan, jun))
        self.assertEqual(bounds(Terminated(jan, jun, dec)), (jan, jun))
        self.assertEqual(bounds(Terminated(jan, False, jun)), (jan, jun))
        self.assertEqual(bounds(Terminated(False, False, False)), (None, None))

    def test_terminated_contract_stops_at_its_terminate_date(self):
        if "is_terminated" not in self.Contract._fields:
            self.skipTest("contract_termination n'est pas installé sur cette base")
        partner = self._client()
        contract = self._contract(partner, "Terminated", start=datetime.date(2026, 1, 1))
        contract.write({"is_terminated": True, "terminate_date": self._day(15)})
        self._reception(partner, 5)
        self._reception(partner, 20)
        move = self.Contract._generate_invoice_draft(
            contract, self.month_start, self.month_end
        )
        self.assertEqual(self._billed(move, "wms_handling"), RATE_IN)

    def test_lifting_a_termination_into_overlap_is_refused(self):
        if "is_terminated" not in self.Contract._fields:
            self.skipTest("contract_termination n'est pas installé sur cette base")
        partner = self._client()
        first = self._contract(
            partner,
            "Terminated early",
            start=datetime.date(2026, 1, 1),
            end=datetime.date(2026, 12, 31),
        )
        first.write({"is_terminated": True, "terminate_date": self._day(15)})
        self._contract(partner, "Takes over", start=self._day(16))
        with self.assertRaisesRegex(ValidationError, "Takes over"):
            first.write({"terminate_date": self._day(20)})
        with self.assertRaisesRegex(ValidationError, "Takes over"):
            first.action_cancel_contract_termination()
