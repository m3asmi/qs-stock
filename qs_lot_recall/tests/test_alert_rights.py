# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, freeze_time, new_test_user, tagged

from ..models.qs_lot_recall_alert import QsLotRecallAlert
from .common import at
from .common_alert import NOTIFICATION, LotRecallAlertCommon


@tagged("post_install", "-at_install")
class TestLotRecallAlertRights(LotRecallAlertCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_b = cls.env["res.company"].create(
            {
                "name": "QS Alert B",
                "qs_recall_notification_partner_ids": [Command.set(cls.authority.ids)],
            }
        )
        cls.env.user.company_ids = [Command.link(cls.company_b.id)]
        cls.env_b = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.company_b.ids))
        both = (cls.company_a | cls.company_b).ids
        cls.deputy_b = new_test_user(
            cls.env,
            login="qs_alert_deputy_b",
            groups=NOTIFICATION,
            company_id=cls.company_b.id,
            company_ids=[Command.set(cls.company_b.ids)],
        )
        cls.deputy_ab = new_test_user(
            cls.env,
            login="qs_alert_deputy_ab",
            groups=NOTIFICATION,
            company_id=cls.company_a.id,
            company_ids=[Command.set(both)],
        )
        cls.lot_a = cls._lot("ALERT-A", cls.flour, company_id=cls.company_a.id)
        cls.lot_b = cls._lot("ALERT-B", cls.flour, company_id=cls.company_b.id)
        cls.receipt_b = cls._receive(cls.lot_b, 10, cls.supplier_1, at(8), env=cls.env_b)

    def test_any_stock_user_records_an_alert(self):
        """§ 4.2, CM-13: the storekeeper, the controller, the manager and the executive
        record an alert; only the manager and the executive delete one not notified."""
        for user in (self.clerk, self.controller, self.manager, self.executive):
            alert = self._alert(user=user)
            self.assertEqual(alert.user_id, user)
        alert = self._alert()
        for user in (self.clerk, self.controller, self.deputy):
            with self.assertRaises(AccessError):
                alert.with_user(user).unlink()
        alert.with_user(self.manager).unlink()
        self.assertFalse(alert.exists())

    def test_controller_opens_an_alert_with_dossiers(self):
        """§ 4.2: the quality controller (Lot hold only, no inventory right) raises an
        alert from the lot and opens it once a dossier is linked; dossiers stay
        outside their rights, so the tab lists none, while the storekeeper sees it."""
        self.assertFalse(self.controller.has_group("stock.group_stock_user"))
        arch = self.env["stock.lot"].with_user(self.controller).get_view(view_type="form")
        self.assertIn('name="action_qs_lot_recall_alert"', arch["arch"])
        action = self.lot_1.with_user(self.controller).action_qs_lot_recall_alert()
        Alert = self.env[action["res_model"]].with_user(self.controller)
        with freeze_time(at(10)):
            form = Form(Alert.with_context(**action["context"]))
            form.risk_description = "Glass fragments found in a bag."
            alert = form.save()
        self.assertEqual(alert.lot_ids, self.lot_1)
        with freeze_time(at(10, 5)):
            alert.with_user(self.clerk).action_assemble_dossiers()
        self.assertEqual(len(alert.sudo().dossier_ids), 1)
        reopened = Form(alert.with_user(self.controller))
        self.assertEqual(reopened.lot_ids.ids, self.lot_1.ids)
        self.assertEqual(len(reopened.dossier_ids), 0)
        self.assertEqual(reopened.affected_lot_ids.ids, self.lot_1.ids)
        self.assertEqual(len(Form(alert.with_user(self.clerk)).dossier_ids), 1)

    def test_storekeeper_and_controller_cannot_notify(self):
        """§ 4.2, CM-13, MA-4: notifying needs the group Recalls: Notification (the
        deputy) or the executive or the manager; a storekeeper or a controller alone is
        refused on the server, whatever the path."""
        alert = self._alert()
        draft = self._notification(alert)
        for user in (self.clerk, self.controller):
            with self.assertRaises(AccessError):
                alert.with_user(user).action_notify()
            with self.assertRaises(AccessError):
                self.env["qs.lot.recall.notification"].with_user(user).create(
                    {"alert_id": alert.id}
                )
            with self.assertRaises(AccessError):
                draft.with_user(user).action_send()
            with self.assertRaises(AccessError):
                draft.with_user(user).read(["measures"])
        for user in (self.executive, self.manager):
            notification = self._notification(alert, user=user)
            self._send(notification, user=user)
            self.assertEqual(notification.sender_id, user)

    def test_company_a_sees_no_alert_of_company_b(self):
        """§ 4.3, § 4.4 test 7, CM-30: an alert and its notifications belong to a
        company; a user of company A sees neither an alert nor a notification of B."""
        alert_a = self._alert(user=self.deputy, lots=self.lot_a)
        self._send(self._notification(alert_a))
        alert_b = self._alert(user=self.deputy_b, lots=self.lot_b)
        notification_b = self._notification(alert_b, user=self.deputy_b)
        self._send(notification_b, user=self.deputy_b)
        self.assertEqual(alert_b.company_id, self.company_b)
        self.assertEqual(notification_b.company_id, self.company_b)
        self.assertEqual(alert_b.dossier_ids.company_id, self.company_b)
        Alert = self.env["qs.lot.recall.alert"].with_user(self.deputy)
        Notification = self.env["qs.lot.recall.notification"].with_user(self.deputy)
        self.assertEqual(Alert.search([]), alert_a)
        self.assertEqual(Notification.search([]).alert_id, alert_a)
        with self.assertRaises(AccessError):
            alert_b.with_user(self.deputy).read(["risk_description"])
        with self.assertRaises(AccessError):
            notification_b.with_user(self.deputy).read(["measures"])
        with self.assertRaises(AccessError):
            Notification.create({"alert_id": alert_b.id})

    def test_no_lot_nor_document_of_b_in_an_alert_of_a(self):
        """§ 4.4 test 11, § 4.3: a user open to A and B, both active, cannot put a lot of
        B in an alert of A, at creation or later, nor take a document of B as its
        source; the server refuses each attempt."""
        both = (self.company_a | self.company_b).ids
        user_env = self.env(
            user=self.deputy_ab, context=dict(self.env.context, allowed_company_ids=both)
        )
        Alert = user_env["qs.lot.recall.alert"]
        vals = {"company_id": self.company_a.id, "risk_description": "Mould."}
        with freeze_time(at(10)):
            with self.assertRaises(UserError):
                Alert.create({**vals, "lot_ids": [Command.set((self.lot_a | self.lot_b).ids)]})
            alert = Alert.create({**vals, "lot_ids": [Command.set(self.lot_a.ids)]})
            with self.assertRaises(UserError):
                alert.write({"lot_ids": [Command.link(self.lot_b.id)]})
            with self.assertRaises(UserError):
                alert.write({"company_id": self.company_b.id})
            with patch.object(
                QsLotRecallAlert, "_qs_source_models", lambda self: ["stock.picking"]
            ):
                with self.assertRaises(UserError):
                    alert.write(
                        {
                            "source_type": "document",
                            "source_ref": f"stock.picking,{self.receipt_b.id}",
                        }
                    )
        self.assertEqual(alert.lot_ids, self.lot_a)
        self.assertEqual(alert.company_id, self.company_a)
