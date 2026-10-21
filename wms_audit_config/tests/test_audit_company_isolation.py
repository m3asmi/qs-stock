# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le journal d'audit ne franchit pas la frontière des sociétés.

Un profil de facturation de la société A, qui ne peut pas lire une ligne de
contrat de la société B, ne doit pas en lire l'historique de prix dans le
journal d'audit (`auditlog.log`, `auditlog.log.line`) ni dans la vue à plat
des lignes (`auditlog.log.line.view`).

Chaque assertion tourne `.with_user(...)` sur un utilisateur réel non
administrateur : en Odoo 20, `env.user` est en sudo pour ses sociétés, et un
test dans l'environnement par défaut ne prouverait rien.
"""
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user

from ..hooks import fill_log_company


class TestAuditCompanyIsolation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "QA Audit Co B"})
        groups = "base.group_user,wms_3pl_billing.group_resp_admin"
        cls.billing_a = new_test_user(
            cls.env,
            login="qa_audit_billing_a",
            groups=groups,
            company_id=cls.company_a.id,
            company_ids=[(6, 0, cls.company_a.ids)],
        )
        cls.billing_ab = new_test_user(
            cls.env,
            login="qa_audit_billing_ab",
            groups=groups,
            company_id=cls.company_a.id,
            company_ids=[(6, 0, (cls.company_a | cls.company_b).ids)],
        )
        cls.dg_b = new_test_user(
            cls.env,
            login="qa_audit_dg_b",
            groups="base.group_user,wms_3pl_billing.group_dg",
            company_id=cls.company_b.id,
            company_ids=[(6, 0, cls.company_b.ids)],
        )
        cls.erp_manager_a = new_test_user(
            cls.env,
            login="qa_audit_erp_manager_a",
            groups="base.group_user,base.group_erp_manager",
            company_id=cls.company_a.id,
            company_ids=[(6, 0, cls.company_a.ids)],
        )
        cls.line_b = cls._contract_line(cls.company_b, price=260.0)
        # OCA 20.0 : le prix stocké d'une ligne de contrat est specific_price.
        cls.line_b.write({"specific_price": 280.0})
        cls.log_lines_b = cls.env["auditlog.log.line"].search(
            [
                ("log_id.model_model", "=", "contract.line"),
                ("log_id.res_id", "=", cls.line_b.id),
                ("field_name", "=", "specific_price"),
            ]
        )

    @classmethod
    def _contract_line(cls, company, price):
        partner = cls.env["res.partner"].create(
            {"name": f"QA audit client {company.name}", "company_id": company.id}
        )
        contract = cls.env["contract.contract"].create(
            {
                "name": f"QA audit contract {company.name}",
                "partner_id": partner.id,
                "company_id": company.id,
            }
        )
        product = cls.env["product.product"].create(
            {"name": f"QA audit storage {company.name}", "type": "service"}
        )
        return cls.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": product.id,
                "name": "QA audit storage line",
                "quantity": 1,
                "price_unit": price,
                "recurring_next_date": "2026-11-01",
                "date_start": "2026-10-01",
            }
        )

    def test_precondition_price_change_of_b_is_audited(self):
        self.assertTrue(
            self.log_lines_b, "le changement de prix de B n'est pas audité"
        )

    def test_log_carries_the_company_of_the_audited_record(self):
        self.assertEqual(self.log_lines_b.log_id.company_id, self.company_b)

    def test_billing_of_a_does_not_read_audit_trail_of_b(self):
        """Le cas prouvé par la sonde : la finance de A lisait les prix de B."""
        with self.assertRaises(AccessError):
            self.line_b.with_user(self.billing_a).read(["price_unit"])
        seen = (
            self.env["auditlog.log.line"]
            .with_user(self.billing_a)
            .search([("id", "in", self.log_lines_b.ids)])
        )
        self.assertFalse(
            seen,
            "la société A lit l'historique de prix de la société B : %s"
            % [(r.sudo().old_value, r.sudo().new_value) for r in seen],
        )
        logs = (
            self.env["auditlog.log"]
            .with_user(self.billing_a)
            .search([("id", "in", self.log_lines_b.log_id.ids)])
        )
        self.assertFalse(logs, "la société A lit les traces de la société B")

    def test_billing_of_a_cannot_read_log_of_b_by_id(self):
        with self.assertRaises(AccessError):
            self.log_lines_b.with_user(self.billing_a).read(["new_value"])

    def test_user_of_both_companies_reads_b_when_b_is_active(self):
        env_ab = self.env(
            user=self.billing_ab,
            context={"allowed_company_ids": [self.company_a.id, self.company_b.id]},
        )
        seen = env_ab["auditlog.log.line"].search([("id", "in", self.log_lines_b.ids)])
        self.assertEqual(seen, self.log_lines_b)

    def test_dg_of_b_reads_the_audit_trail_of_b(self):
        seen = (
            self.env["auditlog.log.line"]
            .with_user(self.dg_b)
            .search([("id", "in", self.log_lines_b.ids)])
        )
        self.assertEqual(seen, self.log_lines_b)

    def test_log_without_company_stays_visible(self):
        """Une trace sur un enregistrement sans société reste partagée."""
        log = self.env["auditlog.log"].create(
            {
                "model_id": self.env.ref("contract.model_contract_line").id,
                "res_id": 0,
                "method": "write",
            }
        )
        self.assertFalse(log.company_id)
        seen = self.env["auditlog.log"].with_user(self.billing_a).search(
            [("id", "=", log.id)]
        )
        self.assertEqual(seen, log)

    def test_export_log_ignores_the_context_company(self):
        """Une trace d'export (sans enregistrement) reste partagée, même
        créée sous une société par défaut dans le contexte."""
        log = (
            self.env["auditlog.log"]
            .with_context(default_company_id=self.company_b.id)
            .create(
                {
                    "model_id": self.env.ref("contract.model_contract_line").id,
                    "method": "export_data",
                }
            )
        )
        self.assertFalse(log.company_id)
        seen = self.env["auditlog.log"].with_user(self.billing_a).search(
            [("id", "=", log.id)]
        )
        self.assertEqual(seen, log)

    def test_flat_line_view_is_isolated_too(self):
        if "auditlog.log.line.view" not in self.env:
            self.skipTest("auditlog.log.line.view absent")
        view = self.env["auditlog.log.line.view"]
        self.assertTrue(view.search([("id", "in", self.log_lines_b.ids)]))
        seen = view.with_user(self.erp_manager_a).search(
            [("id", "in", self.log_lines_b.ids)]
        )
        self.assertFalse(seen, "la vue à plat expose les lignes de la société B")

    def test_existing_logs_are_filled(self):
        """Les traces antérieures au champ reçoivent la société de leur
        enregistrement."""
        logs = self.log_lines_b.log_id
        logs.write({"company_id": False})
        fill_log_company(self.env)
        logs.invalidate_recordset(["company_id"])
        self.assertEqual(logs.company_id, self.company_b)
