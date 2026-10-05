# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le relevé quotidien des réceptions bloquées sans valeur déclarée.

Le blocage à la confirmation n'informe que l'opérateur qui le heurte ; le
relevé informe le responsable logistique, une fois par jour, et se tait
quand rien n'est bloqué.
"""

from datetime import timedelta

from odoo import fields
from odoo.tests.common import TransactionCase, new_test_user


class TestMissingValueDigest(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_in = cls.env.ref("stock.picking_type_in")
        cls.partner = cls.env["res.partner"].create({"name": "Client Digest"})
        cls.manager = new_test_user(
            cls.env,
            login="responsable_digest",
            email="responsable.digest@example.com",
            groups="stock.group_stock_manager,"
            "wms_security.group_responsable_logistique",
        )
        cls.operator = new_test_user(
            cls.env,
            login="cariste_digest",
            email="cariste.digest@example.com",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )

    def setUp(self):
        super().setUp()
        # La base peut porter des réceptions de démonstration en souffrance :
        # le relevé ne doit parler que de celles de ce test.
        self.env["stock.picking"]._wms_missing_value_pickings().write(
            {"state": "cancel"}
        )

    def _receipt(self, days_ago, value=0.0):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_in.id,
                "partner_id": self.partner.id,
                "scheduled_date": fields.Datetime.now() - timedelta(days=days_ago),
                "wms_valeur_declaree": value,
            }
        )

    def test_only_overdue_receipts_without_value_are_listed(self):
        stale = self._receipt(days_ago=2)
        upcoming = self._receipt(days_ago=-2)
        valued = self._receipt(days_ago=2, value=500.0)
        mail = self.env["stock.picking"]._cron_wms_missing_value_digest()
        self.assertTrue(mail, "une réception en souffrance produit un relevé")
        self.assertIn(stale.name, mail.body_html)
        self.assertNotIn(upcoming.name, mail.body_html)
        self.assertNotIn(valued.name, mail.body_html)
        self.assertIn("1", mail.subject)

    def test_nothing_is_sent_when_nothing_is_blocked(self):
        self._receipt(days_ago=-2)
        self._receipt(days_ago=2, value=500.0)
        mails_before = self.env["mail.mail"].search_count([])
        self.assertFalse(self.env["stock.picking"]._cron_wms_missing_value_digest())
        self.assertEqual(self.env["mail.mail"].search_count([]), mails_before)

    def test_the_digest_goes_to_the_logistics_manager(self):
        self._receipt(days_ago=2)
        mail = self.env["stock.picking"]._cron_wms_missing_value_digest()
        self.assertIn(self.manager.partner_id, mail.recipient_ids)
        self.assertNotIn(self.operator.partner_id, mail.recipient_ids)

    def test_without_a_manager_the_company_receives_it(self):
        self.env.ref("wms_security.group_responsable_logistique").sudo().user_ids = [
            (5, 0, 0)
        ]
        self._receipt(days_ago=2)
        mail = self.env["stock.picking"]._cron_wms_missing_value_digest()
        self.assertEqual(mail.recipient_ids, self.env.company.partner_id)
