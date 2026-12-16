# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import freeze_time, new_test_user, tagged

from .common import LotRecallCommon, at


@tagged("post_install", "-at_install")
class TestLotRecallRights(LotRecallCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_b = cls.env["res.company"].create({"name": "QS Recall B"})
        cls.env.user.company_ids = [Command.link(cls.company_b.id)]
        cls.env_b = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.company_b.ids))
        cls.clerk_b = new_test_user(
            cls.env,
            login="qs_recall_clerk_b",
            groups="stock.group_stock_user",
            company_id=cls.company_b.id,
            company_ids=[Command.set(cls.company_b.ids)],
        )
        cls.lot_a = cls._lot("SALT-A", cls.flour, company_id=cls.company_a.id)
        cls.lot_b = cls._lot("SALT-B", cls.flour, company_id=cls.company_b.id)
        cls.receipt_a = cls._receive(cls.lot_a, 10, cls.supplier_1, at(8))
        cls.receipt_b = cls._receive(cls.lot_b, 10, cls.supplier_1, at(8), env=cls.env_b)

    def _dossier(self, lot, user, companies=None):
        lot = lot.with_user(user)
        if companies:
            lot = lot.with_context(allowed_company_ids=companies.ids)
        with freeze_time(at(12)):
            action = lot.action_qs_lot_recall_dossier()
        return self.env["qs.lot.recall.dossier"].browse(action["res_id"])

    def test_company_a_sees_nothing_of_company_b(self):
        """CM-12, CM-30, § 4.4 test 7, § 4.2: a storekeeper assembles and reads the
        dossiers of his company; a user of company A sees neither a dossier nor a line of
        company B."""
        dossier_a = self._dossier(self.lot_a, self.clerk)
        dossier_b = self._dossier(self.lot_b, self.clerk_b)
        self.assertEqual(dossier_a.company_id, self.company_a)
        self.assertEqual(dossier_b.company_id, self.company_b)
        Dossier = self.env["qs.lot.recall.dossier"]
        Line = self.env["qs.lot.recall.dossier.line"]
        self.assertEqual(Dossier.with_user(self.clerk).search([]), dossier_a)
        self.assertEqual(Dossier.with_user(self.clerk_b).search([]), dossier_b)
        self.assertEqual(Line.with_user(self.clerk).search([]), dossier_a.line_ids)
        self.assertFalse(Line.with_user(self.clerk).search([("dossier_id", "=", dossier_b.id)]))
        self.assertEqual(dossier_a.with_user(self.clerk).lot_line_ids.picking_id, self.receipt_a)
        with self.assertRaises(AccessError):
            dossier_b.with_user(self.clerk).read(["lot_id"])
        with self.assertRaises(AccessError):
            dossier_b.line_ids.with_user(self.clerk).read(["quantity"])
        with self.assertRaises(AccessError):
            self._dossier(self.lot_b, self.clerk)

    def test_assembled_with_the_rights_of_the_user(self):
        """CM-12, CM-30, § 4.4 test 7: the dossier is assembled with the user's rights,
        without sudo, and never mixes two companies: a lot shared by all companies,
        received by A and by B, gives each company a dossier of its own transfers only,
        even to a user working in both."""
        shared = self._lot("SALT-SHARED", self.flour)
        self.assertFalse(shared.company_id)
        receipt_a = self._receive(shared, 5, self.supplier_1, at(9))
        receipt_b = self._receive(shared, 7, self.supplier_2, at(10), env=self.env_b)
        both = new_test_user(
            self.env,
            login="qs_recall_clerk_ab",
            groups="stock.group_stock_user",
            company_id=self.company_a.id,
            company_ids=[Command.set((self.company_a | self.company_b).ids)],
        )
        cases = [
            (self.clerk, None, self.company_a, receipt_a, 5),
            (self.clerk_b, None, self.company_b, receipt_b, 7),
            (both, self.company_a | self.company_b, self.company_a, receipt_a, 5),
        ]
        for user, companies, company, receipt, quantity in cases:
            dossier = self._dossier(shared, user, companies)
            self.assertEqual(dossier.company_id, company)
            self.assertEqual(dossier.lot_line_ids.picking_id, receipt)
            self.assertEqual(dossier.with_user(user).qty_received, quantity)
