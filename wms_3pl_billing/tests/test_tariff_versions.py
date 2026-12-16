# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Un tarif validé s'applique au mois de facturation suivant (décision du
11 octobre 2026) ; le mois en cours garde la version précédente.

La première version validée d'un modèle tarifaire n'a pas de devancière :
elle vaut depuis toujours, mois de sa validation compris. Une version validée
ne se modifie plus ; on en tire une nouvelle version brouillon.
"""

import datetime

from freezegun import freeze_time
from psycopg2 import IntegrityError

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common_invoice_generation import TestWmsInvoiceGenerationBase
from .common_overrun_billing import TestWmsOverrunBillingBase

MAY = datetime.date(2026, 5, 1)
JUNE = datetime.date(2026, 6, 1)


@tagged("post_install", "-at_install")
class TestTariffVersions(TestWmsOverrunBillingBase):
    def _new_version(self, tariff, **values):
        action = tariff.action_new_version()
        version = self.env["wms.tariff.config"].browse(action["res_id"])
        version.write(values)
        return version

    def _two_versions(self):
        """20 DH validé le 10 mai, puis 30 DH validé le 20 mai."""
        with freeze_time("2026-05-10 12:00:00"):
            first = self._tariff(forfait_amount=20.0)
        second = self._new_version(first, forfait_amount=30.0)
        with freeze_time("2026-05-20 12:00:00"):
            second.action_validate()
        return first, second

    def _forfait_billed(self, day):
        """Montant du forfait facturé pour la période ``day`` → ``day``."""
        self._full_series(datetime.datetime.combine(day, datetime.time.min), [0] * 24)
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, day, day
        )
        return move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_forfait"
        ).price_subtotal

    def test_validated_version_applies_from_the_next_billing_month(self):
        first, second = self._two_versions()
        self._forfait_line(date_start=MAY)

        self.assertFalse(first.effective_month, "la première version vaut depuis toujours")
        self.assertEqual(second.effective_month, JUNE)
        self.assertAlmostEqual(self._forfait_billed(MAY), 20.0, places=2)
        self.assertAlmostEqual(self._forfait_billed(JUNE), 30.0, places=2)

    def test_one_validated_version_per_effective_month(self):
        _first, second = self._two_versions()
        third = self._new_version(second, forfait_amount=40.0)
        with freeze_time("2026-05-25 12:00:00"), self.assertRaises(ValidationError):
            third.action_validate()

    def test_only_one_draft_version_per_tariff_model(self):
        with freeze_time("2026-05-10 12:00:00"):
            first = self._tariff(forfait_amount=20.0)
        self._new_version(first)
        with self.assertRaises(ValidationError):
            first.action_new_version()

    def test_a_validated_version_is_never_deleted(self):
        """Ni facturée ni pas encore en vigueur : une version validée reste,
        superutilisateur compris ; seul un brouillon se supprime."""
        _first, second = self._two_versions()
        draft = self._new_version(second, forfait_amount=40.0)
        with self.assertRaises(UserError):
            second.sudo().unlink()
        draft.unlink()
        self.assertFalse(draft.exists())
        self.assertTrue(second.exists())

    def test_deleting_the_contract_keeps_its_validated_versions(self):
        with freeze_time("2026-05-10 12:00:00"):
            tariff = self._tariff(forfait_amount=20.0)
        with self.assertRaises(UserError):
            self.contract.sudo().unlink()
        self.assertTrue(tariff.exists())

        # Un contrat qui n'a que des brouillons se supprime, avec eux. Un client
        # à lui : self.owner a déjà son contrat de facturation actif.
        other_owner = self.env["res.partner"].create({"name": "Client sans version"})
        other = self.env["contract.contract"].create(
            {"name": "Contrat sans version validée", "partner_id": other_owner.id}
        )
        draft = self.env["wms.tariff.config"].create(
            {"contract_id": other.id, "tariff_model": "forfait"}
        )
        other.unlink()
        self.assertFalse(draft.exists())

    def test_versions_are_unique_in_the_database(self):
        """Deux transactions concurrentes passent la contrainte Python ; la
        base refuse quand même un second brouillon ou un second « depuis
        toujours »."""
        with freeze_time("2026-05-10 12:00:00"):
            tariff = self._tariff(forfait_amount=20.0)
        self._new_version(tariff)
        self.env.flush_all()
        # Un second brouillon, puis une seconde version « depuis toujours ».
        for state in ("draft", "validated"):
            with (
                self.assertRaises(IntegrityError),
                mute_logger("odoo.sql_db"),
                self.env.cr.savepoint(),
            ):
                self.env.cr.execute(
                    "INSERT INTO wms_tariff_config "
                    "(contract_id, tariff_model, validation_state, late_rule) "
                    "VALUES (%s, 'forfait', %s, 'none')",
                    (self.contract.id, state),
                )

    def test_nobody_demotes_or_relinks_a_validated_version(self):
        with freeze_time("2026-05-10 12:00:00"):
            tariff = self._tariff(forfait_amount=20.0)
        line = self._forfait_line(date_start=MAY)
        # Superutilisateur compris : rien ne ramène une version validée en
        # brouillon, où elle redeviendrait modifiable et supprimable.
        for vals in (
            {"validation_state": "draft"},
            {"line_id": line.id},
            {"effective_month": JUNE},
        ):
            with self.assertRaises(ValidationError):
                tariff.sudo().write(vals)
        self.assertEqual(tariff.validation_state, "validated")


@tagged("post_install", "-at_install")
class TestStorageVersionPrice(TestWmsInvoiceGenerationBase):
    """L'entreposage d'un mois se facture au tarif de la version de ce mois."""

    def _storage_line(self, move):
        return move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id.qty_type == "wms_storage"
        )

    def _storage_versions(self):
        """20 DH en vigueur en mai, 30 DH en juin ; la ligne de contrat dit 10."""
        self._validate_and_confirm()
        tariffs = self.env["wms.tariff.config"]
        current = self.contract.wms_tariff_config_ids
        for validated_on, rate in (("2026-04-20", 20.0), ("2026-05-20", 30.0)):
            version = tariffs.browse(current.action_new_version()["res_id"])
            version.write({"rate_storage": rate})
            with freeze_time(f"{validated_on} 12:00:00"):
                version.action_validate()
            current = version

    def test_the_contract_generator_prices_storage_at_the_version_rate(self):
        """Le bouton de facturation du contrat (OCA) lit la même version."""
        self._storage_versions()
        self.assertEqual(self.line.price_unit, 10.0)
        self.assertAlmostEqual(self.line._prepare_invoice_line()["price_unit"], 20.0)

    def test_a_skipped_empty_storage_line_stays_empty(self):
        """« Ignorer les quantités nulles » : sans palette, OCA ne reçoit
        rien à facturer, pas une ligne d'une unité au tarif."""
        owner = self.env["res.partner"].create({"name": "Client sans palette"})
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat vide",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
                "skip_zero_qty": True,
            }
        )
        self.env["wms.tariff.config"].create(
            {"contract_id": contract.id, "tariff_model": "storage", "rate_storage": 20.0}
        ).action_validate()
        line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "Storage",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 10.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": MAY,
            }
        )
        contract.action_wms_validate()
        self.assertEqual(line._prepare_invoice_line(), {})

    def test_each_month_is_invoiced_at_its_version_rate(self):
        self._storage_versions()

        may = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, MAY, datetime.date(2026, 5, 31)
        )
        june = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, JUNE, datetime.date(2026, 6, 30)
        )

        self.assertAlmostEqual(self._storage_line(may).quantity, 21.0, places=2)
        self.assertAlmostEqual(self._storage_line(may).price_unit, 20.0, places=2)
        self.assertAlmostEqual(self._storage_line(may).price_subtotal, 420.0, places=2)
        self.assertAlmostEqual(self._storage_line(june).quantity, 21.0, places=2)
        self.assertAlmostEqual(self._storage_line(june).price_unit, 30.0, places=2)
        self.assertAlmostEqual(self._storage_line(june).price_subtotal, 630.0, places=2)
