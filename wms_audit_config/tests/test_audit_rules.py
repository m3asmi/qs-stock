# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo.tests.common import TransactionCase

from .test_business_day_wiring import _wms_category_vals

#: Les dix familles d'opérations critiques : six que la tâche déduit des
#: endroits où le métier exige ailleurs une trace, quatre de l'exigence client.
CRITICAL_MODELS = (
    "wms.tariff.config",  # modification d'un tarif
    "wms.pallet",  # modification d'une valeur déclarée
    "wms.zone.derogation",  # dérogation sanitaire
    "stock.picking",  # validation de réception
    "account.move",  # validation de facture
    "wms.occupancy.record",  # écriture d'occupation
    # Exigence client du 12 octobre 2026 : emplacements, lots et péremptions,
    # contrats.
    "stock.lot",
    "stock.location",
    "contract.contract",
    "contract.line",
)


class TestAuditRules(TransactionCase):
    """INV-136 — aucune opération critique n'est silencieuse."""

    def _rule_for(self, model_name):
        return self.env["auditlog.rule"].search(
            [("model_id.model", "=", model_name)], limit=1
        )

    def test_every_critical_family_is_audited(self):
        """Les dix familles portent une règle réellement abonnée."""
        for model_name in CRITICAL_MODELS:
            with self.subTest(model=model_name):
                rule = self._rule_for(model_name)
                self.assertTrue(
                    rule, "aucune règle d'audit pour %s" % model_name
                )
                self.assertEqual(
                    rule.state,
                    "confirmed",
                    "règle %s en draft : rien n'est journalisé" % model_name,
                )

    def test_before_and_after_values_are_kept(self):
        """`full` est la seule valeur qui conserve la valeur d'avant."""
        for model_name in CRITICAL_MODELS:
            with self.subTest(model=model_name):
                rule = self._rule_for(model_name)
                self.assertEqual(
                    rule.log_type,
                    "full",
                    "règle %s en 'fast' : la valeur d'avant est perdue"
                    % model_name,
                )

    def test_write_is_logged(self):
        """Les règles couvrent la modification, pas seulement la création."""
        for model_name in CRITICAL_MODELS:
            with self.subTest(model=model_name):
                self.assertTrue(self._rule_for(model_name).log_write)

    def test_tariff_change_is_provable(self):
        """FLOW-095 — un tarif passé de 260 à 280 DH laisse une preuve.

        La preuve attendue : la valeur avant, la valeur
        après, l'auteur et l'horodatage.
        """
        owner = self.env["res.partner"].create({"name": "QA Owner audit"})
        contract = self.env["contract.contract"].create(
            {
                "name": "QA 3PL Contract audit",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
            }
        )
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                "rate_storage_late": 5.0,
                "late_rule": "fixed_day_23",
            }
        )

        tariff.write({"rate_storage": 280.0})

        line = self.env["auditlog.log.line"].search(
            [
                ("log_id.model_model", "=", "wms.tariff.config"),
                ("log_id.res_id", "=", tariff.id),
                ("field_name", "=", "rate_storage"),
                ("log_id.method", "=", "write"),
            ],
            limit=1,
        )
        self.assertTrue(line, "la modification de tarif n'a laissé aucune trace")
        self.assertEqual(float(line.old_value), 260.0)
        self.assertEqual(float(line.new_value), 280.0)
        self.assertEqual(line.log_id.user_id, self.env.user)
        self.assertTrue(line.log_id.create_date)

    def _write_line(self, record, field_name):
        return self.env["auditlog.log.line"].search(
            [
                ("log_id.model_model", "=", record._name),
                ("log_id.res_id", "=", record.id),
                ("field_name", "=", field_name),
                ("log_id.method", "=", "write"),
            ],
            order="id desc",
            limit=1,
        )

    def test_lot_expiry_change_is_provable(self):
        """Exigence client du 12 octobre 2026 : la date de péremption d'un lot."""
        product = self.env["product.product"].create(
            {
                "name": "QA Lot audit",
                "is_storable": True,
                "tracking": "lot",
                **_wms_category_vals(self.env),
            }
        )
        lot = self.env["stock.lot"].create(
            {
                "name": "QA-LOT-AUDIT",
                "product_id": product.id,
                "expiration_date": "2026-11-30 12:00:00",
            }
        )

        lot.write({"expiration_date": "2026-12-31 12:00:00"})

        line = self._write_line(lot, "expiration_date")
        self.assertTrue(line, "le changement de péremption n'a laissé aucune trace")
        self.assertIn("2026-11-30", line.old_value)
        self.assertIn("2026-12-31", line.new_value)
        self.assertEqual(line.log_id.user_id, self.env.user)

    def test_contract_price_change_is_provable(self):
        """Exigence client du 12 octobre 2026 : le prix d'une ligne de contrat."""
        self.env.user.group_ids |= self.env.ref("wms_3pl_billing.group_resp_admin")
        owner = self.env["res.partner"].create({"name": "QA Owner contract audit"})
        contract = self.env["contract.contract"].create(
            {
                "name": "QA Contract audit",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
            }
        )
        product = self.env["product.product"].create(
            {
                "name": "QA Contract audit service",
                "type": "service",
                **_wms_category_vals(self.env),
            }
        )
        contract_line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": product.id,
                "name": "QA audited line",
                "quantity": 1.0,
                "price_unit": 260.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": "2026-05-01",
            }
        )

        contract_line.write({"price_unit": 280.0})

        # `price_unit` est calculé, non stocké (OCA contract) : son inverse
        # écrit le prix saisi dans `specific_price`, que le journal conserve.
        line = self._write_line(contract_line, "specific_price")
        self.assertTrue(line, "le changement de prix n'a laissé aucune trace")
        self.assertEqual(float(line.old_value), 260.0)
        self.assertEqual(float(line.new_value), 280.0)
