# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.tests import freeze_time, new_test_user

from odoo.addons.mail.tests.common import MockEmail

from .common import LotRecallCommon, at

NOTIFICATION = "qs_lot_recall.group_lot_recall_notification"
MANAGER = "qs_lot_recall.group_lot_recall_manager"
EXECUTIVE = "qs_lot_recall.group_lot_recall_direction"


class LotRecallAlertCommon(LotRecallCommon, MockEmail):
    """The flour lot L1 of the mill, 100 received at 8 h, 30 delivered to Grocer One at
    9 h. The authority is the default recipient of the company's notifications. Users:
    the storekeeper (clerk), the quality controller (controller), a notification deputy,
    the recall manager and the executive, each with these groups only."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.deputy = new_test_user(cls.env, login="qs_recall_deputy", groups=NOTIFICATION)
        cls.manager = new_test_user(cls.env, login="qs_recall_manager", groups=MANAGER)
        cls.executive = new_test_user(cls.env, login="qs_recall_executive", groups=EXECUTIVE)
        cls.authority = cls.env["res.partner"].create(
            {"name": "Market Surveillance", "email": "surveillance@example.com"}
        )
        cls.company_a.qs_recall_notification_partner_ids = [Command.set(cls.authority.ids)]
        cls.lot_1 = cls._lot("L1", cls.flour, ref="MILL-77")
        cls.receipt_1 = cls._receive(cls.lot_1, 100, cls.supplier_1, at(8))
        cls.delivery_1 = cls._deliver([(cls.lot_1, 30)], cls.address_1, at(9))

    def _admin(self):
        """An administrator (Settings) who is also recall manager: not the superuser."""
        return self.env["res.users"].create(
            {
                "name": "Recall Administrator",
                "login": "qs_recall_admin",
                "group_ids": [
                    Command.set(
                        [
                            self.env.ref("base.group_system").id,
                            self.env.ref(MANAGER).id,
                        ]
                    )
                ],
            }
        )

    def _alert(self, user=None, when=None, lots=None, **vals):
        """An alert recorded by `user` (the storekeeper) at `when` (10 h)."""
        with freeze_time(when or at(10)):
            return (
                self.env["qs.lot.recall.alert"]
                .with_user(user or self.clerk)
                .create(
                    {
                        "lot_ids": [Command.set((self.lot_1 if lots is None else lots).ids)],
                        "risk_description": "Glass fragments found in a bag.",
                        **vals,
                    }
                )
            )

    def _notification(self, alert, user=None, when=None):
        """The notification prepared from `alert` by `user` (the deputy) at `when`
        (10 h 10), its measures written."""
        user = user or self.deputy
        with freeze_time(when or at(10, 10)):
            action = alert.with_user(user).action_notify()
        notification = self.env["qs.lot.recall.notification"].browse(action["res_id"])
        notification.with_user(user).measures = "Lot L1 blocked; customers informed."
        return notification

    def _send(self, notification, user=None, when=None):
        """Send through Odoo's mail gateway mock: in test mode Odoo skips the sending
        and leaves the emails outgoing; the mock sends them for real states."""
        with freeze_time(when or at(10, 20)), self.mock_mail_gateway():
            notification.with_user(user or self.deputy).action_send()
