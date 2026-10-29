# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import at
from .common_alert import LotRecallAlertCommon


@tagged("post_install", "-at_install")
class TestLotRecallNotificationSend(LotRecallAlertCommon):
    """MA-3: what a localization adds to the notification of a risk follows the
    dossiers actually sent, and a localization can judge them before anything of the
    sending is written."""

    def _hook(self, method, function):
        """Patch `method` of the notification, existing or not."""
        model = type(self.env["qs.lot.recall.notification"])
        return patch.object(model, method, function, create=True)

    def _recall_values(self, alert):
        """The open recalls' values of a localization: a traceability rubric naming
        the alert's latest dossiers, so that it shows which dossiers it was made from."""

        def values(recalls):
            dossiers = alert._qs_latest_dossiers().values()
            return {
                "traceability_info": "Recall part, dossiers "
                + ", ".join(str(dossier.id) for dossier in dossiers)
            }

        return patch.object(type(self.env["qs.lot.recall"]), "_qs_notification_values", values)

    def test_unedited_rubric_composed_again_at_the_sending(self):
        """MA-3: the value the open recalls give a rubric is part of its preparation:
        right after the prefill the rubric is left as prepared, and the sending
        composes it again the same way, from the dossiers it assembles."""
        alert = self._alert()
        with self._recall_values(alert):
            notification = self._notification(alert)
            preview = alert.dossier_ids
            self.assertEqual(notification.traceability_info, f"Recall part, dossiers {preview.id}")
            self.assertEqual(notification.traceability_prefill, notification.traceability_info)
            self._send(notification)
        sent = notification.dossier_ids
        self.assertEqual(len(sent), 1)
        self.assertNotEqual(sent, preview)
        self.assertEqual(notification.traceability_info, f"Recall part, dossiers {sent.id}")
        self.assertEqual(notification.traceability_prefill, notification.traceability_info)

    def test_rewritten_rubric_kept_with_recall_values(self):
        """MA-3: a rubric the user rewrote leaves as written, whatever the open
        recalls give it."""
        alert = self._alert()
        with self._recall_values(alert):
            notification = self._notification(alert)
            notification.with_user(self.deputy).traceability_info = "Lot L1: see annex."
            self._send(notification)
        self.assertEqual(notification.state, "sent")
        self.assertEqual(notification.traceability_info, "Lot L1: see annex.")

    def test_check_after_assembly_sees_the_dossiers_sent(self):
        """MA-3: the extension point is called once per sending, before anything of it
        is written, with the dossiers it has just assembled, a delivery made after the
        prefill included, and the rubrics about to leave."""
        alert = self._alert()
        notification = self._notification(alert)
        preview = alert.dossier_ids
        messages = notification.message_ids
        self._deliver([(self.lot_1, 5)], self.customer_2, at(10, 15))
        calls = []

        def observe(sending, dossiers, values):
            calls.append(
                {
                    "notification": sending,
                    "dossiers": dossiers,
                    "values": dict(values),
                    "state": sending.state,
                    "date_sent": sending.date_sent,
                    "messages": sending.message_ids,
                }
            )

        with self._hook("_qs_check_after_assembly", observe):
            self._send(notification)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call["notification"], notification)
        self.assertEqual(call["dossiers"], notification.dossier_ids)
        self.assertFalse(call["dossiers"] & preview)
        self.assertEqual(
            call["dossiers"].customer_line_ids.partner_id, self.customer_1 | self.customer_2
        )
        self.assertEqual(call["values"]["traceability_info"], notification.traceability_info)
        self.assertIn(self.customer_2.display_name, call["values"]["traceability_info"])
        self.assertEqual(
            (call["state"], call["date_sent"], call["messages"]), ("draft", False, messages)
        )
        self.assertEqual(notification.state, "sent")

    def test_refusal_after_assembly_leaves_nothing(self):
        """MA-3: a localization refusing the sending at the extension point leaves
        nothing of it: the request rolls back, the dossiers just assembled included (a
        savepoint stands for the request here); and before the point nothing of the
        sending is written, no message, no email, the notification a draft (read below
        without the savepoint)."""
        alert = self._alert()
        notification = self._notification(alert)
        preview = alert.dossier_ids
        messages = notification.message_ids
        assembled = []

        def refuse(sending, dossiers, values):
            assembled.append(dossiers)
            raise UserError("Refused by the localization.")

        with self._hook("_qs_check_after_assembly", refuse):
            refused = None
            try:
                with self.env.cr.savepoint():
                    self._send(notification)
            except UserError as error:
                refused = error
            self.assertIsInstance(refused, UserError)
            self.env.invalidate_all()
            self.assertEqual(alert.dossier_ids, preview)
            self.assertEqual(notification.state, "draft")
            self.assertEqual(notification.message_ids, messages)
            self.assertFalse(self._mails)

            refused = None
            try:
                self._send(notification)
            except UserError as error:
                refused = error
        self.assertIsInstance(refused, UserError)
        self.env.invalidate_all()
        self.assertRecordValues(
            notification,
            [{"state": "draft", "date_sent": False, "sender_id": False, "mailed_emails": False}],
        )
        self.assertFalse(notification.dossier_ids)
        self.assertFalse(notification.mailed_partner_ids)
        self.assertEqual(notification.message_ids, messages)
        self.assertFalse(self._mails)
        self.assertFalse(alert.notified)
        # The assembly is all that precedes the point: the request's rollback takes it.
        self.assertEqual(len(assembled), 2)
        self.assertEqual(alert.dossier_ids - preview, assembled[-1])
