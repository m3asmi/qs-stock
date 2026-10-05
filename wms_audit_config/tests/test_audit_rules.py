# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo.tests.common import TransactionCase

#: Les six familles d'opérations critiques, telles que la tâche les
#: déduit des endroits où le métier exige ailleurs une trace.
CRITICAL_MODELS = (
    "wms.tariff.config",  # modification d'un tarif
    "wms.pallet",  # modification d'une valeur déclarée
    "wms.zone.derogation",  # dérogation sanitaire
    "stock.picking",  # validation de réception
    "account.move",  # validation de facture
    "wms.occupancy.record",  # écriture d'occupation
)


class TestAuditRules(TransactionCase):
    """INV-136 — aucune opération critique n'est silencieuse."""

    def _rule_for(self, model_name):
        return self.env["auditlog.rule"].search(
            [("model_id.model", "=", model_name)], limit=1
        )

    def test_every_critical_family_is_audited(self):
        """Les six familles portent une règle réellement abonnée."""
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
