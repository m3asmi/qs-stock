# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import base64
import smtplib
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import freeze_time, new_test_user, tagged
from odoo.tools import mute_logger

from ..models.qs_lot_recall_alert import QsLotRecallAlert
from .common import at
from .common_alert import LotRecallAlertCommon


@tagged("post_install", "-at_install")
class TestLotRecallAlert(LotRecallAlertCommon):
    def test_alert_records_the_time_the_risk_became_known(self):
        """CM-13, MA-4: a storekeeper records the knowledge of a risk on lot L1, with its
        date and hour (now by default), its author and the description of the risk; the
        time is never in the future and the author is always the user who records."""
        alert = self._alert()
        self.assertRecordValues(
            alert,
            [
                {
                    "date_known": at(10),
                    "user_id": self.clerk.id,
                    "company_id": self.company_a.id,
                    "source_type": "lot",
                    "notified": False,
                }
            ],
        )
        self.assertEqual(alert.lot_ids, self.lot_1)
        self.assertTrue(alert.name.startswith("ALERT/"))
        earlier = self._alert(date_known=at(7, 30), when=at(10, 5))
        self.assertEqual(earlier.date_known, at(7, 30))
        with self.assertRaises(ValidationError):
            self._alert(date_known=at(11), when=at(10))
        with self.assertRaises(AccessError):
            self._alert(user_id=self.manager.id)
        with self.assertRaises(ValidationError):
            self._alert(lots=self.env["stock.lot"])
        # No lot_ids at all in the values: the constraint on lot_ids would not run.
        with self.assertRaises(ValidationError), freeze_time(at(10)):
            self.env["qs.lot.recall.alert"].with_user(self.clerk).create(
                {"risk_description": "Glass fragments found in a bag."}
            )

    def test_alert_source_document_read_with_the_user_rights(self):
        """CM-13: a source document the user cannot read is refused, though the
        constraint on the source runs as superuser; the superuser may link it."""
        cron = self.env.ref("base.autovacuum_job")
        with patch.object(QsLotRecallAlert, "_qs_source_models", lambda self: ["ir.cron"]):
            with self.assertRaises(AccessError):
                self._alert(source_type="document", source_ref=f"ir.cron,{cron.id}")
            alert = self._alert(source_type="lot")
            with self.assertRaises(AccessError):
                alert.with_user(self.clerk).write(
                    {"source_type": "document", "source_ref": f"ir.cron,{cron.id}"}
                )
            with freeze_time(at(10)):
                linked = self.env["qs.lot.recall.alert"].create(
                    {
                        "lot_ids": [Command.set(self.lot_1.ids)],
                        "risk_description": "Glass fragments found in a bag.",
                        "source_type": "document",
                        "source_ref": f"ir.cron,{cron.id}",
                    }
                )
            self.assertEqual(linked.source_ref, cron)

    def test_alert_sources(self):
        """CM-13: an alert comes from a lot, from external information (said where it
        came from) or from a document of another module, of a model a module adds to the
        list (none here: no dependency on the module of the document)."""
        with self.assertRaises(ValidationError):
            self._alert(source_type="external")
        external = self._alert(source_type="external", source_info="Supplier's recall letter")
        self.assertEqual(external.source_info, "Supplier's recall letter")
        self.assertEqual(self.env["qs.lot.recall.alert"]._qs_source_models(), [])
        with self.assertRaises(ValidationError):
            self._alert(source_type="document")
        with patch.object(
            QsLotRecallAlert, "_qs_source_models", lambda self: ["stock.picking"]
        ):
            alert = self._alert(
                source_type="document", source_ref=f"stock.picking,{self.delivery_1.id}"
            )
            self.assertEqual(alert.source_ref, self.delivery_1)

    def test_alert_dossier_gives_lots_suppliers_customers(self):
        """MA-4, CM-13, CM-12: the dossier of the alert, assembled on demand with the
        rights of the user, gives the lots, the suppliers and the customers touched."""
        alert = self._alert()
        with freeze_time(at(10, 5)):
            alert.with_user(self.clerk).action_assemble_dossiers()
        dossier = alert.dossier_ids
        self.assertEqual(dossier.lot_id, self.lot_1)
        self.assertEqual(dossier.user_id, self.clerk)
        self.assertEqual(dossier.company_id, self.company_a)
        self.assertEqual(alert.affected_lot_ids, self.lot_1)
        self.assertEqual(alert.supplier_ids, self.supplier_1)
        self.assertEqual(alert.customer_ids, self.customer_1)

    def test_dossier_link_is_set_by_the_server_only(self):
        """CM-13: the dossiers, the author and the deputy flag of an alert are written by
        the server only; a client's context cannot carry the marker."""
        alert = self._alert()
        other = self._alert()
        with freeze_time(at(10, 5)):
            other.with_user(self.clerk).action_assemble_dossiers()
        clerk_alert = alert.with_user(self.clerk)
        for vals in (
            {"dossier_ids": [Command.link(other.dossier_ids.id)]},
            {"user_id": self.manager.id},
            {"deputies_alerted": True},
        ):
            with self.assertRaises(AccessError):
                clerk_alert.write(vals)
            with self.assertRaises(AccessError):
                clerk_alert.with_context(qs_lot_recall_alert_write="1").write(vals)
        self.assertFalse(alert.dossier_ids)

    def test_notified_before_and_without_recall(self):
        """CM-13, MA-4: an alert recorded at 10 h on L1 is notified at 10 h 20 by the
        deputy, no recall being opened; the four rubrics start from the alert and its
        dossier, the recipients from the company; the proof keeps 10 h and 10 h 20, the
        dossier is linked at the first sending and the notification leaves by email."""
        alert = self._alert()
        notification = self._notification(alert)
        self.assertIn("L1", notification.product_identification)
        self.assertIn("MILL-77", notification.product_identification)
        self.assertEqual(notification.risk_description, "Glass fragments found in a bag.")
        self.assertIn("Flour Mill", notification.traceability_info)
        self.assertIn("Grocer One", notification.traceability_info)
        self.assertEqual(notification.partner_ids, self.authority)
        self.assertEqual(notification.state, "draft")
        self._send(notification)
        self.assertRecordValues(
            notification,
            [
                {
                    "state": "sent",
                    "date_known": at(10),
                    "date_sent": at(10, 20),
                    "sender_id": self.deputy.id,
                }
            ],
        )
        self.assertRecordValues(alert, [{"notified": True, "date_notified": at(10, 20)}])
        self.assertEqual(notification.dossier_ids.lot_id, self.lot_1)
        self.assertEqual(notification.mailed_partner_ids, self.authority)
        message = notification.message_ids.filtered(lambda msg: msg.message_type == "comment")
        self.assertEqual(len(message.attachment_ids), 1)

    def test_dossiers_sent_are_assembled_at_the_sending(self):
        """CM-13, MA-4, CM-12: the dossiers built when the notification is prepared are a
        preview; the sending assembles them again and links them to the notification it
        sends, so a delivery made between the two is in the dossier sent."""
        alert = self._alert()
        notification = self._notification(alert)
        preview = alert.dossier_ids
        self.assertEqual(preview.customer_line_ids.partner_id, self.customer_1)
        self._deliver([(self.lot_1, 5)], self.customer_2, at(10, 15))
        self._send(notification)
        sent = notification.dossier_ids
        self.assertEqual(len(sent), 1)
        self.assertNotEqual(sent, preview)
        self.assertEqual(sent.date, at(10, 20))
        self.assertEqual(sent.customer_line_ids.partner_id, self.customer_1 | self.customer_2)
        self.assertEqual(sent.qty_delivered, 35)
        self.assertIn(sent, alert.dossier_ids)
        # The traceability rubric left as prepared follows the dossiers sent.
        self.assertIn(self.customer_2.display_name, notification.traceability_info)
        with self.assertRaises(AccessError):
            notification.with_user(self.deputy).write({"dossier_ids": [Command.set(preview.ids)]})

    def test_prepared_rubric_follows_after_an_assembly_in_between(self):
        """CM-13: a delivery then an Assemble Dossiers between the preparation and the
        sending leave the rubric as prepared: it still follows the dossiers sent."""
        alert = self._alert()
        notification = self._notification(alert)
        self._deliver([(self.lot_1, 5)], self.customer_2, at(10, 15))
        with freeze_time(at(10, 16)):
            alert.with_user(self.deputy).action_assemble_dossiers()
        self._send(notification)
        self.assertIn(self.customer_2.display_name, notification.traceability_info)

    def test_lot_removed_from_the_alert_leaves_the_rubric(self):
        """CM-13: a lot assembled then removed from the alert is not in the traceability
        rubric of its notification."""
        alert = self._alert()
        alert.with_user(self.deputy).action_assemble_dossiers()
        lot_2 = self._lot("L2", self.flour, ref="MILL-78")
        self._receive(lot_2, 10, self.supplier_1, at(8))
        alert.with_user(self.clerk).lot_ids = [Command.set(lot_2.ids)]
        notification = self._notification(alert)
        self.assertIn("Lot L2 ", notification.traceability_info)
        self.assertNotIn("Lot L1 ", notification.traceability_info)
        self._send(notification)
        self.assertNotIn("Lot L1 ", notification.traceability_info)

    def test_identification_follows_the_lots_at_the_sending(self):
        """CM-13: a draft prepared for L1 whose alert's lots become L2 is sent with the
        identification of L2, as its dossiers and traceability rubric."""
        alert = self._alert()
        notification = self._notification(alert)
        self.assertIn("lot L1", notification.product_identification)
        lot_2 = self._lot("L2", self.flour, ref="MILL-78")
        self._receive(lot_2, 10, self.supplier_1, at(8))
        alert.with_user(self.clerk).lot_ids = [Command.set(lot_2.ids)]
        self._send(notification)
        self.assertIn("lot L2", notification.product_identification)
        self.assertNotIn("lot L1", notification.product_identification)
        self.assertEqual(notification.dossier_ids.lot_id, lot_2)

    def test_rewritten_identification_is_kept(self):
        """CM-13: an identification the user rewrote is sent as written."""
        alert = self._alert()
        notification = self._notification(alert)
        notification.with_user(self.deputy).product_identification = "Flour, lot L1 only."
        lot_2 = self._lot("L2", self.flour, ref="MILL-78")
        self._receive(lot_2, 10, self.supplier_1, at(8))
        alert.with_user(self.clerk).lot_ids = [Command.set(lot_2.ids)]
        self._send(notification)
        self.assertEqual(notification.product_identification, "Flour, lot L1 only.")

    def test_followers_get_no_email_of_the_sending(self):
        """CM-13: only the recipients get the notification; a follower subscribed to
        the notes of the notification gets no email of its sending."""
        notification = self._notification(self._alert())
        follower = new_test_user(
            self.env,
            login="qs_recall_follower",
            email="follower@example.com",
            notification_type="email",
        )
        notification.message_subscribe(
            follower.partner_id.ids, subtype_ids=self.env.ref("mail.mt_note").ids
        )
        self._send(notification)
        self.assertEqual(notification.state, "sent")
        sent_to = [address for mail in self._mails for address in mail["email_to"]]
        self.assertTrue(any("surveillance@example.com" in address for address in sent_to))
        self.assertFalse(any("follower@example.com" in address for address in sent_to))

    def test_rewritten_traceability_rubric_is_kept(self):
        """CM-13: a traceability rubric the user rewrote is sent as written, the
        dossiers sent being assembled all the same."""
        notification = self._notification(self._alert())
        notification.with_user(self.deputy).traceability_info = "Lot L1: see annex."
        self._deliver([(self.lot_1, 5)], self.customer_2, at(10, 15))
        self._send(notification)
        self.assertEqual(notification.traceability_info, "Lot L1: see annex.")
        self.assertEqual(notification.dossier_ids.qty_delivered, 35)

    def test_email_left_for_some_recipients_only(self):
        """CM-13, MA-4: when the email leaves for one recipient and not for another,
        the notification is sent and its proof keeps the recipient reached only; the
        failure is posted on it, a new draft is prepared for the other recipient and
        the sender gets an activity on the alert. No outgoing email copy is kept."""
        ministry = self.env["res.partner"].create(
            {"name": "Ministry", "email": "ministry@example.com"}
        )
        alert = self._alert()
        notification = self._notification(alert)
        notification.with_user(self.deputy).partner_ids = [Command.link(ministry.id)]
        with (
            freeze_time(at(10, 20)),
            self.mock_mail_gateway(mail_unlink_sent=True),
            self.mock_send_email_delivery_exception(
                [ministry.email_formatted, ministry.email]
            ),
            mute_logger("odoo.addons.mail.models.mail_mail"),
        ):
            notification.with_user(self.deputy).action_send()
        self.assertEqual(notification.state, "sent")
        self.assertEqual(notification.mailed_partner_ids, self.authority)
        self.assertNotIn("ministry@example.com", notification.mailed_emails)
        self.assertTrue(alert.notified)
        draft = alert.with_user(self.deputy).notification_ids.filtered(
            lambda item: item.state == "draft"
        )
        self.assertEqual(draft.partner_ids, ministry)
        self.assertEqual(draft.measures, notification.measures)
        self.assertEqual(alert.activity_ids.user_id, self.deputy)
        self.assertIn("Ministry", alert.activity_ids.note)
        self.assertFalse(
            self.env["mail.mail"].sudo().search([("model", "=", notification._name)])
        )

    def test_smtp_session_lost_keeps_the_emails_gone(self):
        """CM-13, MA-4: Odoo re-raises a lost SMTP session; the email already gone to
        one recipient keeps its proof, the recipient not reached gets a new draft."""
        ministry = self.env["res.partner"].create(
            {"name": "Ministry", "email": "ministry@example.com"}
        )
        alert = self._alert()
        notification = self._notification(alert)
        notification.with_user(self.deputy).partner_ids = [Command.link(ministry.id)]
        with (
            freeze_time(at(10, 20)),
            self.mock_mail_gateway(),
            mute_logger("odoo.addons.mail.models.mail_mail"),
        ):
            send_current = self.send_email_mocked.side_effect

            def _send_email(model, message, **kwargs):
                if "ministry@example.com" in message["To"]:
                    raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
                return send_current(model, message, **kwargs)

            self.send_email_mocked.side_effect = _send_email
            notification.with_user(self.deputy).action_send()
        self.assertEqual(notification.state, "sent")
        self.assertEqual(notification.mailed_partner_ids, self.authority)
        self.assertTrue(alert.notified)
        draft = alert.with_user(self.deputy).notification_ids.filtered(
            lambda item: item.state == "draft"
        )
        self.assertEqual(draft.partner_ids, ministry)

    def test_caller_defaults_do_not_reach_the_sending(self):
        """MA-4: a default of the caller's context (here the acknowledgement date)
        reaches neither the new draft of a partial delivery nor the proof."""
        ministry = self.env["res.partner"].create(
            {"name": "Ministry", "email": "ministry@example.com"}
        )
        alert = self._alert()
        notification = self._notification(alert)
        notification.with_user(self.deputy).partner_ids = [Command.link(ministry.id)]
        with (
            freeze_time(at(10, 20)),
            self.mock_mail_gateway(),
            self.mock_send_email_delivery_exception(
                [ministry.email_formatted, ministry.email]
            ),
            mute_logger("odoo.addons.mail.models.mail_mail"),
        ):
            notification.with_user(self.deputy).with_context(
                default_ack_date=at(10, 30)
            ).action_send()
        self.assertEqual(notification.state, "sent")
        self.assertFalse(notification.ack_date)
        draft = alert.with_user(self.deputy).notification_ids.filtered(
            lambda item: item.state == "draft"
        )
        self.assertEqual(draft.partner_ids, ministry)
        self.assertFalse(draft.ack_date)

    def test_post_cannot_fill_the_acknowledgement_file(self):
        """MA-4: a message posted on a sent notification with a default_res_field in
        its context leaves the acknowledgement file empty."""
        notification = self._notification(self._alert())
        self._send(notification)
        notification.with_user(self.deputy).with_context(
            default_res_field="ack_file"
        ).message_post(body="Receipt", attachments=[("receipt.pdf", b"forged")])
        self.assertFalse(notification.ack_file)

    def test_number_zero_is_a_complementary_value(self):
        """MA-4: a complementary number 0 is printed, not taken for an empty value."""
        Lot = self.env["stock.lot"]
        self.assertEqual(Lot._qs_recall_property_text({"type": "integer", "value": 0}), "0")
        self.assertEqual(Lot._qs_recall_property_text({"type": "float", "value": 0.0}), "0.0")
        self.assertFalse(Lot._qs_recall_property_text({"type": "integer", "value": False}))

    def test_one_email_per_recipient(self):
        """CM-13, MA-4: by email, each chosen recipient gets an email of its own at its
        own address, with the printed notification; the proof keeps who was mailed and
        at which address."""
        ministry = self.env["res.partner"].create(
            {"name": "Ministry", "email": "ministry@example.com"}
        )
        notification = self._notification(self._alert())
        notification.with_user(self.deputy).partner_ids = [Command.link(ministry.id)]
        self._send(notification)
        message = notification.message_ids.filtered(lambda msg: msg.message_type == "comment")
        mails = self.env["mail.mail"].search([("mail_message_id", "=", message.id)])
        self.assertEqual(len(mails), 2)
        self.assertEqual(
            sorted(mails.mapped("email_to")),
            sorted([self.authority.email_formatted, ministry.email_formatted]),
        )
        self.assertEqual(len(mails.attachment_ids), 1)
        self.assertEqual(notification.mailed_partner_ids, self.authority | ministry)
        self.assertIn("ministry@example.com", notification.mailed_emails)
        self.assertIn("surveillance@example.com", notification.mailed_emails)

    def test_created_as_draft_whatever_the_context(self):
        """CM-13: a notification is born a draft without proof; the context's default_*
        keys cannot make it sent or acknowledged, the superuser included."""
        alert = self._alert()
        Notification = self.env["qs.lot.recall.notification"]
        cases = [
            ("default_state", "sent"),
            ("default_sent", True),
            ("default_date_sent", at(9)),
            ("default_date_known", at(8)),
            ("default_sender_id", self.manager.id),
            ("default_ack_date", at(11)),
            ("default_ack_filename", "receipt.pdf"),
            ("default_ack_file", "c2lnbmVk"),
            ("default_mailed_emails", "x@example.com"),
        ]
        for key, value in cases:
            with self.subTest(key=key), freeze_time(at(10, 10)):
                if key == "default_sent":
                    # No such field: nothing reaches the record, the notification is a draft.
                    draft = Notification.with_user(self.deputy).with_context(
                        **{key: value}
                    ).create({"alert_id": alert.id})
                    self.assertEqual(draft.state, "draft")
                    continue
                for env_notification in (Notification.with_user(self.deputy), Notification):
                    with self.assertRaises(AccessError):
                        env_notification.with_context(**{key: value}).create(
                            {"alert_id": alert.id}
                        )
        self.assertFalse(alert.notified)

    def test_notified_flag_set_by_the_sending_only(self):
        """CM-13, MA-4: an alert is marked notified by the sending only, never reset,
        the superuser included; a notified alert stays undeletable."""
        admin = self._admin()
        alert = self._alert()
        for alert_env in (alert.with_user(self.manager), alert.with_user(admin), alert.sudo()):
            with self.assertRaises(AccessError):
                alert_env.write({"notified": True})
            with self.assertRaises(AccessError):
                alert_env.with_context(qs_lot_recall_alert_notified="1").write(
                    {"notified": True}
                )
        with self.assertRaises(AccessError), freeze_time(at(10, 5)):
            self.env["qs.lot.recall.alert"].with_context(default_notified=True).create(
                {"lot_ids": [Command.set(self.lot_1.ids)], "risk_description": "Mould."}
            )
        self._send(self._notification(alert))
        self.assertTrue(alert.notified)
        for alert_env in (alert.with_user(self.manager), alert.with_user(admin), alert.sudo()):
            for vals in ({"notified": False}, {"date_notified": False}):
                with self.assertRaises(AccessError):
                    alert_env.write(vals)
            with self.assertRaises(UserError):
                alert_env.unlink()
        self.assertTrue(alert.notified)
        self.assertEqual(alert.date_notified, at(10, 20))

    def test_sending_message_is_closed(self):
        """CM-13, MA-4: the message that carried a sent notification is neither changed
        nor deleted, by the manager, the administrator or the superuser, save the fields
        mail itself updates; it follows the notification only when the superuser deletes
        that notification."""
        admin = self._admin()
        notification = self._notification(self._alert())
        self._send(notification)
        message = notification.message_ids.filtered(lambda msg: msg.message_type == "comment")
        for message_env in (message.with_user(self.manager), message.with_user(admin), message):
            with self.assertRaises(UserError):
                message_env.write({"body": "Changed"})
            with self.assertRaises(UserError):
                message_env.unlink()
        message.write({"message_id": "<technical@example.com>"})
        self.assertEqual(message.message_id, "<technical@example.com>")
        messages = notification.message_ids
        notification.unlink()
        self.assertFalse(messages.exists())

    def test_properties_frozen_at_the_sending(self):
        """CM-13, MA-4: the complementary fields are frozen at the sending, definition and
        values: a later change of the company's definition leaves the notification sent
        and its print as they were."""
        company = self.company_a
        company.qs_recall_notification_properties_definition = [
            {"name": "reference_number", "string": "Authority Reference", "type": "char"}
        ]
        notification = self._notification(self._alert())
        notification.with_user(self.deputy).properties = {"reference_number": "DPC-2026-42"}
        self._send(notification)
        company.qs_recall_notification_properties_definition = [
            {"name": "other", "string": "Other Field", "type": "char"}
        ]
        notification.invalidate_recordset()
        self.assertEqual(
            notification._qs_properties_lines(), [("Authority Reference", "DPC-2026-42")]
        )
        self.assertEqual(notification.properties_text, "Authority Reference: DPC-2026-42")
        html = (
            self.env["ir.actions.report"]
            ._render_qweb_html(
                "qs_lot_recall.action_report_lot_recall_notification", notification.ids
            )[0]
            .decode()
        )
        self.assertIn("DPC-2026-42", html)
        self.assertNotIn("Other Field", html)

    def test_other_channel_joins_the_printed_notification(self):
        """CM-13: by another channel than email (a registered letter), the sending needs
        the proof of dispatch; the printed notification and that proof are joined to the
        record without being emailed; the recipient needs no email address; the proof
        of dispatch is frozen with the notification."""
        alert = self._alert()
        notification = self._notification(alert)
        ministry = self.env["res.partner"].create({"name": "Ministry"})
        notification.with_user(self.deputy).write(
            {"channel": "registered_mail", "partner_ids": [Command.set(ministry.ids)]}
        )
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self._send(notification)
        self.env.invalidate_all()
        self.assertEqual(notification.state, "draft")
        self.assertFalse(alert.notified)
        notification.with_user(self.deputy).write(
            {
                "dispatch_file": base64.b64encode(b"Registered letter receipt 1A2B").decode(),
                "dispatch_filename": "receipt-1A2B.pdf",
            }
        )
        self._send(notification)
        message = notification.message_ids.filtered(lambda msg: msg.message_type == "comment")
        self.assertFalse(message.partner_ids)
        self.assertEqual(len(message.attachment_ids), 2)
        receipt = message.attachment_ids.filtered(lambda att: att.name == "receipt-1A2B.pdf")
        self.assertEqual(receipt.raw.content, b"Registered letter receipt 1A2B")
        self.assertEqual(notification.state, "sent")
        self.assertTrue(alert.notified)
        with self.assertRaises(UserError):
            notification.with_user(self.manager).write(
                {"dispatch_file": base64.b64encode(b"Another receipt").decode()}
            )

    def test_email_not_delivered_is_not_a_sending(self):
        """CM-13, MA-4: when the email cannot leave (mail server unreachable), the
        notification is not sent: it stays a draft without proof, its alert is not
        notified and the deputies are still alerted after the internal delay."""
        self.company_a.qs_recall_deputy_delay = 2
        self.company_a.qs_recall_deputy_ids = [Command.set(self.deputy.ids)]
        alert = self._alert()
        notification = self._notification(alert)
        with (
            patch.object(
                type(self.env["ir.mail_server"]),
                "_connect__",
                side_effect=OSError("Connection refused"),
            ),
            self.assertRaises(UserError),
            self.env.cr.savepoint(),
        ):
            self._send(notification)
        self.env.invalidate_all()
        self.assertRecordValues(
            notification,
            [{"state": "draft", "date_sent": False, "sender_id": False, "mailed_emails": False}],
        )
        self.assertFalse(notification.mailed_partner_ids)
        self.assertFalse(alert.notified)
        with freeze_time(at(12)):
            self.env["qs.lot.recall.alert"]._cron_qs_alert_deputies()
        self.assertEqual(alert.activity_ids.user_id, self.deputy)

    def test_sending_refused_when_incomplete(self):
        """MA-4, CM-13: a notification without description of the risk, without one of
        the other rubrics or without recipient cannot leave; by email, neither can it
        reach a recipient without email address."""
        alert = self._alert()
        notification = self._notification(alert).with_user(self.deputy)
        cases = [
            {"risk_description": "  "},
            {"measures": False},
            {"product_identification": False},
            {"traceability_info": False},
            {"partner_ids": [Command.clear()]},
            {"partner_ids": [Command.set(self.customer_2.ids)]},
        ]
        for vals in cases:
            with self.subTest(vals=vals), self.assertRaises(UserError):
                with self.env.cr.savepoint():
                    notification.write(vals)
                    self._send(notification)
        self.assertEqual(notification.state, "draft")
        self.assertFalse(alert.notified)

    def test_sent_notification_is_evidence(self):
        """CM-13, MA-4: a sent notification is neither modified nor deleted, the
        administrator included (only the superuser), nor are its attachments and the
        message that carried it; its proof fields are set by the sending only; the time
        of a notified alert stays and the alert is never deleted, superuser included."""
        alert = self._alert()
        draft = self._notification(alert)
        with self.assertRaises(AccessError):
            draft.with_user(self.deputy).write({"date_sent": at(9)})
        with self.assertRaises(AccessError):
            draft.with_user(self.deputy).with_context(
                qs_lot_recall_notification_proof="1"
            ).write({"state": "sent"})
        self._send(draft)
        admin = self._admin()
        for user in (self.deputy, admin):
            sent = draft.with_user(user)
            with self.assertRaises(UserError):
                sent.write({"measures": "Changed"})
            with self.assertRaises(UserError):
                sent.unlink()
            with self.assertRaises(UserError):
                sent.alert_id.write({"date_known": at(9)})
        message = draft.message_ids.filtered(lambda msg: msg.message_type == "comment")
        with self.assertRaises(AccessError):
            message.attachment_ids.with_user(admin).unlink()
        with self.assertRaises(UserError):
            draft.with_user(self.deputy)._message_update_content(message, body="Changed")
        with self.assertRaises(UserError):
            alert.with_user(admin).unlink()
        with self.assertRaises(UserError):
            alert.sudo().unlink()
        draft.write({"measures": "Corrected by the superuser"})
        self.assertEqual(draft.measures, "Corrected by the superuser")

    def test_acknowledgement_added_once(self):
        """CM-13: the acknowledgement (date, document) is added after the sending, never
        before it nor in the future, and never changes afterwards."""
        notification = self._notification(self._alert())
        Ack = self.env["qs.lot.recall.notification.ack"].with_user(self.deputy)

        def ack(when, at_time):
            with freeze_time(at_time):
                wizard = Ack.create(
                    {
                        "notification_id": notification.id,
                        "ack_date": when,
                        "ack_file": "c2lnbmVkIHJlY2VpcHQ=",
                        "ack_filename": "receipt.pdf",
                    }
                )
                wizard.action_confirm()

        with self.assertRaises(UserError):
            ack(at(10, 30), at(10, 40))
        self._send(notification)
        with self.assertRaises(UserError):
            ack(at(10, 15), at(10, 40))
        with self.assertRaises(UserError):
            ack(at(11), at(10, 40))
        ack(at(10, 30), at(10, 40))
        sent = notification.with_user(self.deputy)
        self.assertEqual(sent.ack_date, at(10, 30))
        self.assertEqual(sent.ack_file.content, b"signed receipt")
        with self.assertRaises(UserError):
            ack(at(10, 35), at(10, 45))
        with self.assertRaises(AccessError):
            sent.write({"ack_date": at(10, 35)})

    def test_deputies_alerted_after_the_internal_delay(self):
        """CM-13, MA-4: with an internal delay of 2 hours, an alert of 10 h not notified
        gives each deputy an activity at 12 h, once; nothing at 11 h 59; nothing for an
        alert notified at 11 h. A deputy belongs to the group Recalls: Notification."""
        self.company_a.write(
            {"qs_recall_deputy_delay": 2, "qs_recall_deputy_ids": [Command.set(self.deputy.ids)]}
        )
        with self.assertRaises(ValidationError):
            self.company_a.qs_recall_deputy_ids = [Command.link(self.clerk.id)]
        late = self._alert()
        notified = self._alert()
        self._send(self._notification(notified), when=at(11))
        Alert = self.env["qs.lot.recall.alert"]

        def deputy_activities(alert):
            return alert.activity_ids.filtered(lambda activity: activity.user_id == self.deputy)

        with freeze_time(at(11, 59)):
            Alert._cron_qs_alert_deputies()
        self.assertFalse(deputy_activities(late))
        with freeze_time(at(12)):
            Alert._cron_qs_alert_deputies()
        self.assertEqual(len(deputy_activities(late)), 1)
        self.assertEqual(
            deputy_activities(late).activity_type_id,
            self.env.ref("mail.mail_activity_data_todo"),
        )
        self.assertFalse(deputy_activities(notified))
        with freeze_time(at(13)):
            Alert._cron_qs_alert_deputies()
        self.assertEqual(len(deputy_activities(late)), 1)

    def test_no_delay_no_activity(self):
        """CM-13: an internal delay of 0 alerts nobody."""
        self.company_a.qs_recall_deputy_ids = [Command.set(self.deputy.ids)]
        alert = self._alert()
        with freeze_time(at(10, days=3)):
            self.env["qs.lot.recall.alert"]._cron_qs_alert_deputies()
        self.assertFalse(alert.activity_ids)

    def test_print_and_export(self):
        """CM-13, MA-4: the notification prints its four rubrics, its complementary
        fields (a definition of the company) and its proof; alerts and notifications
        export to a spreadsheet."""
        self.company_a.qs_recall_notification_properties_definition = [
            {"name": "reference_number", "string": "Authority Reference", "type": "char"}
        ]
        alert = self._alert()
        notification = self._notification(alert)
        notification.with_user(self.deputy).properties = {"reference_number": "DPC-2026-42"}
        self._send(notification)
        html = (
            self.env["ir.actions.report"]
            ._render_qweb_html(
                "qs_lot_recall.action_report_lot_recall_notification", notification.ids
            )[0]
            .decode()
        )
        for text in (
            "Glass fragments found in a bag.",
            "Lot L1 blocked; customers informed.",
            "Flour Mill",
            "Authority Reference",
            "DPC-2026-42",
            "Market Surveillance",
        ):
            self.assertIn(text, html)
        self.deputy.group_ids = [Command.link(self.env.ref("base.group_allow_export").id)]
        rows = alert.with_user(self.deputy).export_data(["name", "date_known", "lot_ids"])["datas"]
        self.assertEqual(rows[0][0], alert.name)
        rows = notification.with_user(self.deputy).export_data(
            ["alert_id", "state", "date_sent", "measures"]
        )["datas"]
        self.assertEqual(rows[0][1], "Sent")
        self.assertEqual(rows[0][3], "Lot L1 blocked; customers informed.")
