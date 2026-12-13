# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""L'état d'un dépassement reporté ne change que par la facturation
(``_wms_settle``, ``_wms_reopen``) : ni une écriture directe, même en sudo, ni
une valeur par défaut, et un mois régularisé ne se supprime pas."""
from datetime import date

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged

from ..models.wms_overrun_deferral import _STATE_GRANT


@tagged("-at_install", "post_install")
class TestOverrunDeferralStateGuard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client report gardé"})
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Contrat report gardé",
                "partner_id": cls.owner.id,
                "company_id": cls.env.company.id,
            }
        )
        # Reads deferrals, writes none (security/ir.access.csv).
        cls.admin = new_test_user(
            cls.env,
            login="deferral_state_guard_admin",
            groups="wms_3pl_billing.group_resp_admin",
        )
        # The billing writes deferrals in sudo, which keeps the user: its
        # personal defaults and its context still reach the creation.
        cls.Deferral = cls.env["wms.overrun.deferral"].with_user(cls.admin).sudo()

    def _vals(self, day=1, **extra):
        return {
            "contract_id": self.contract.id,
            "owner_id": self.owner.id,
            "company_id": self.env.company.id,
            "date_start": date(2026, 9, day),
            "date_end": date(2026, 9, 30),
            "missing_count": 1,
            **extra,
        }

    def test_state_is_not_written_directly(self):
        deferral = self.Deferral.create(self._vals())
        with self.assertRaises(AccessError):
            deferral.with_user(self.admin).sudo(False).write({"state": "regularised"})
        for state in ("open", "regularised"):
            with self.subTest(state=state), self.assertRaises(UserError):
                deferral.write({"state": state})
        self.assertEqual(deferral.state, "open")

    def test_billing_settles_and_reopens(self):
        deferral = self.Deferral.create(self._vals())
        deferral._wms_settle(3, date(2026, 10, 1))
        self.assertEqual(deferral.state, "regularised")
        self.assertEqual(deferral.regularised_on, date(2026, 10, 1))
        deferral._wms_reopen()
        self.assertEqual(deferral.state, "open")
        self.assertFalse(deferral.regularised_on)

    def test_the_billing_grant_serves_one_write_only(self):
        deferral = self.Deferral.create(self._vals())
        deferral._wms_settle(3, date(2026, 10, 1))
        self.assertNotIn(_STATE_GRANT, self.env.cr.cache)
        with self.assertRaises(UserError):
            deferral.write({"state": "open"})
        other = self.Deferral.create(self._vals(day=2))
        # A grant for one deferral does not cover a wider write, and is spent.
        self.env.cr.cache[_STATE_GRANT] = (frozenset(other.ids), "regularised")
        with self.assertRaises(UserError):
            (deferral | other).write({"state": "regularised"})
        self.assertNotIn(_STATE_GRANT, self.env.cr.cache)
        self.assertEqual(other.state, "open")

    def test_deferral_is_born_open(self):
        with self.assertRaises(UserError):
            self.Deferral.create(self._vals(state="regularised"))
        self.assertEqual(
            self.Deferral.with_context(default_state="regularised")
            .create(self._vals(day=2))
            .state,
            "open",
        )
        self.env["ir.default"].set(
            "wms.overrun.deferral", "state", "regularised", user_id=self.admin.id
        )
        self.assertEqual(self.Deferral.create(self._vals(day=3)).state, "open")

    def test_a_regularised_deferral_is_not_deleted(self):
        settled = self.Deferral.create(self._vals())
        settled._wms_settle(3, date(2026, 10, 1))
        with self.assertRaises(UserError):
            settled.unlink()
        self.assertTrue(settled.exists())
        still_open = self.Deferral.create(self._vals(day=2))
        still_open.unlink()
        self.assertFalse(still_open.exists())
