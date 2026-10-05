# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""L'export de stock du portail est réservé, en interne, au stock et à Finance.

Pour un utilisateur interne, l'export ne restreint pas les propriétaires et lit
le stock élevé : l'ouvrir à tout utilisateur interne donnait le stock à une
date de n'importe quel client à un profil sans aucun droit stock (décision du
2026-10-03).
"""
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user


class TestPortalInternalAccess(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client export interne"})

    def _export_as(self, groups, login):
        user = new_test_user(self.env, login=login, groups=groups)
        return self.env["wms.portal.stock.history"].with_user(user).create(
            {
                "owner_partner_ids": [(6, 0, self.owner.ids)],
                "history_date": "2026-09-30",
            }
        )

    def test_internal_user_without_stock_or_finance_is_refused(self):
        with self.assertRaises(AccessError):
            self._export_as("base.group_user,wms_security.group_commercial", "export_commercial")

    def test_stock_user_and_finance_may_export(self):
        self.assertTrue(self._export_as("stock.group_stock_user", "export_stock"))
        self.assertTrue(
            self._export_as("base.group_user,wms_security.group_finance", "export_finance")
        )
