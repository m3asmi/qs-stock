# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import smtplib
from types import MappingProxyType

from markupsafe import Markup

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import clean_context, format_datetime, formatLang

from .res_company import NOTIFICATION_GROUP

# Private markers: Python objects put in the context by this module only. A client's
# context comes from JSON and can never hold them.
PROOF_WRITE_KEY = "qs_lot_recall_notification_proof"
PROOF_WRITE = object()
# Set by the unlink of notifications the superuser deletes: their messages follow.
UNLINK_KEY = "qs_lot_recall_notification_unlink"
UNLINK = object()

CHANNELS = [
    ("email", "Email"),
    ("registered_mail", "Registered Letter"),
    ("hand_delivery", "Hand Delivery"),
    ("portal", "Portal"),
    ("other", "Other"),
]
RUBRICS = ("product_identification", "risk_description", "traceability_info", "measures")


class QsLotRecallNotification(models.Model):
    """The notification of a risk, from an alert, before or without any recall.

    Once sent it is evidence: nobody but the superuser changes or deletes it. Paths
    guarded, besides this model's create, write and unlink:
    - create: a notification is born a draft without proof, whatever the values or the
      context's default_* keys, the superuser included;
    - ir.access restriction "sent notification": write and unlink only on a draft, so
      the attachments of a sent notification (the printed notification, the
      acknowledgement) cannot be changed or deleted either (ir.attachment checks write
      access on the record, base/models/ir_attachment.py:_compute_res_access);
    - mail.message write and unlink (models/mail_message.py): the messages of a sent
      notification, the one that carried it included, superuser included, save the
      technical fields mail itself updates;
    - the acknowledgement: written once, through the acknowledgement wizard only;
    - the complementary fields: a snapshot of their definition and values is taken at
      the sending, so a later change of the company's definition leaves it as sent."""

    _name = "qs.lot.recall.notification"
    _description = "Lot Recall Notification"
    _inherit = ["mail.thread"]
    _order = "id desc"
    _check_company_auto = True
    # Posting a note on a sent notification needs no write access: it changes no proof.
    _mail_post_access = "read"

    # Set by the sending (or the acknowledgement) only.
    _qs_proof_fields = frozenset(
        {
            "state",
            "date_known",
            "date_sent",
            "sender_id",
            "dossier_ids",
            "mailed_partner_ids",
            "mailed_emails",
            "properties_snapshot",
            "ack_date",
            "ack_file",
            "ack_filename",
        }
    )
    # Frozen once sent.
    _qs_frozen_fields = (
        frozenset(
            {
                "alert_id",
                "properties",
                "partner_ids",
                "channel",
                "dispatch_file",
                "dispatch_filename",
                "identification_prefill",
                "traceability_prefill",
                *RUBRICS,
            }
        )
        | _qs_proof_fields
    )

    alert_id = fields.Many2one(
        "qs.lot.recall.alert",
        string="Alert",
        required=True,
        readonly=True,
        index=True,
        ondelete="cascade",
        check_company=True,
    )
    company_id = fields.Many2one(
        related="alert_id.company_id", store=True, index=True, string="Company"
    )
    state = fields.Selection(
        [("draft", "Draft"), ("sent", "Sent")],
        required=True,
        default="draft",
        readonly=True,
        copy=False,
        tracking=True,
    )
    product_identification = fields.Text(
        string="Identification of the Product or Lot",
        help="Exact identification of the product or of the lot.",
    )
    # The identification as prepared from the alert's lots: while the user leaves it so,
    # the sending replaces it by the identification of the alert's lots at that time.
    identification_prefill = fields.Text(readonly=True)
    risk_description = fields.Text(
        string="Description of the Risk", help="Complete description of the risk."
    )
    traceability_info = fields.Text(
        string="Traceability Information",
        help="The information to trace the product: lots, suppliers, customers, quantities.",
    )
    # The traceability rubric as prepared from the dossiers: while the user leaves it so,
    # the sending replaces it by the text of the dossiers sent.
    traceability_prefill = fields.Text(readonly=True)
    measures = fields.Text(
        string="Measures Taken or Planned",
        help="Measures taken or planned to prevent the risk.",
    )
    properties = fields.Properties(
        string="Complementary Fields",
        definition="company_id.qs_recall_notification_properties_definition",
        copy=True,
    )
    properties_snapshot = fields.Json(
        readonly=True,
        copy=False,
        help="Definition and values of the complementary fields, taken at the sending.",
    )
    properties_text = fields.Text(
        string="Complementary Fields as Sent", compute="_compute_properties_text"
    )
    partner_ids = fields.Many2many(
        "res.partner",
        "qs_lot_recall_notification_partner_rel",
        "notification_id",
        "partner_id",
        string="Recipients",
        check_company=True,
    )
    channel = fields.Selection(CHANNELS, required=True, default="email")
    # The two proofs are stored in the record, not as attachments: an attachment created
    # through the chatter with res_field set would otherwise stand for them.
    dispatch_file = fields.Binary(
        string="Proof of Dispatch",
        attachment=False,
        copy=False,
        help="The proof that the notification left by a channel other than email: the "
        "registered letter receipt, the hand delivery slip, the portal filing receipt...",
    )
    dispatch_filename = fields.Char(copy=False)
    date_known = fields.Datetime(
        string="Known Since",
        readonly=True,
        copy=False,
        help="When the risk became known, from the alert, frozen at the sending.",
    )
    date_sent = fields.Datetime(
        string="Sent On",
        readonly=True,
        copy=False,
        help="Time of the server at the sending; never entered.",
    )
    sender_id = fields.Many2one("res.users", string="Sent By", readonly=True, copy=False)
    dossier_ids = fields.Many2many(
        "qs.lot.recall.dossier",
        "qs_lot_recall_notification_dossier_rel",
        "notification_id",
        "dossier_id",
        string="Dossiers Sent",
        readonly=True,
        copy=False,
        check_company=True,
        help="The traceability dossiers assembled at the sending, one per lot of the alert.",
    )
    mailed_partner_ids = fields.Many2many(
        "res.partner",
        "qs_lot_recall_notification_mailed_partner_rel",
        "notification_id",
        "partner_id",
        string="Mailed To",
        readonly=True,
        copy=False,
        help="The recipients an email was sent to, one each.",
    )
    mailed_emails = fields.Text(
        string="Email Addresses",
        readonly=True,
        copy=False,
        help="The addresses the emails were sent to, as they were at the sending.",
    )
    ack_date = fields.Datetime(string="Acknowledged On", readonly=True, copy=False)
    ack_file = fields.Binary(
        string="Acknowledgement", attachment=False, readonly=True, copy=False
    )
    ack_filename = fields.Char(readonly=True, copy=False)

    @api.depends("alert_id.name", "state", "date_sent")
    @api.depends_context("tz")
    def _compute_display_name(self):
        for notification in self:
            if notification.state == "sent":
                when = format_datetime(self.env, notification.date_sent, dt_format="short")
            else:
                when = self.env._("Draft")
            notification.display_name = f"{notification.alert_id.name or ''} ({when})"

    @api.depends("state", "properties_snapshot")
    def _compute_properties_text(self):
        for notification in self:
            lines = notification._qs_properties_lines() if notification.state == "sent" else []
            notification.properties_text = "\n".join(f"{label}: {text}" for label, text in lines)

    # CRUD

    @api.model_create_multi
    def create(self, vals_list):
        Alert = self.env["qs.lot.recall.alert"]
        if not self.env.su:
            self._qs_check_notify_right()
        for vals in vals_list:
            if not vals.get("alert_id"):
                continue  # refused by the required alert
            alert = Alert.browse(vals["alert_id"])
            # The notification joins its alert: the user must be able to change that alert.
            alert.check_access("write")
            for name, value in self._qs_prefill_values(alert).items():
                vals.setdefault(name, value)
            if "partner_ids" not in vals:
                vals["partner_ids"] = [Command.set(self._qs_default_recipients(alert).ids)]
        notifications = super().create(vals_list)
        # Checked on the records created, not on the values: the context's default_*
        # keys reach the record without being in the values. Superuser included.
        if self.env.context.get(PROOF_WRITE_KEY) is not PROOF_WRITE:
            notifications._qs_check_born_draft()
        return notifications

    def _qs_check_born_draft(self):
        for notification in self:
            ack_file = notification.ack_file
            if (
                notification.state != "draft"
                or notification.date_known
                or notification.date_sent
                or notification.sender_id
                or notification.dossier_ids
                or notification.mailed_partner_ids
                or notification.mailed_emails
                or notification.properties_snapshot
                or notification.ack_date
                or notification.ack_filename
                or (ack_file and ack_file.size)
            ):
                raise AccessError(
                    self.env._(
                        "A notification is created as a draft, without sending nor "
                        "acknowledgement."
                    )
                )

    def write(self, vals):
        if not self.env.su:
            self._qs_check_proof_fields(vals)
            frozen = self._qs_frozen_fields.intersection(vals)
            if "alert_id" in vals:
                raise UserError(self.env._("The alert of a notification never changes."))
            if frozen and any(notification.state == "sent" for notification in self):
                raise UserError(
                    self.env._("A sent notification is evidence: it cannot be modified.")
                )
        return super().write(vals)

    @api.model
    def _qs_check_proof_fields(self, vals):
        if self._qs_proof_fields.intersection(vals) and (
            self.env.context.get(PROOF_WRITE_KEY) is not PROOF_WRITE
        ):
            raise AccessError(
                self.env._(
                    "The state, the times, the sender and the acknowledgement of a "
                    "notification are set by its sending and its acknowledgement only."
                )
            )

    # Not an @api.ondelete hook: mail.thread.unlink deletes the messages before it runs.
    def unlink(self):
        if not self.env.su and any(notification.state == "sent" for notification in self):
            # pylint: disable-next=no-raise-unlink
            raise UserError(self.env._("A sent notification is evidence: it cannot be deleted."))
        # Only the superuser reaches here with a sent notification: its messages, closed to
        # everyone else (mail.message), follow it.
        return super(QsLotRecallNotification, self.with_context(**{UNLINK_KEY: UNLINK})).unlink()

    # Extension points (a localization adds its recipients, its rubrics, its checks)

    @api.model
    def _qs_default_recipients(self, alert):
        """The recipients a notification of `alert` starts with."""
        return alert.company_id.qs_recall_notification_partner_ids

    @api.model
    def _qs_prefill_values(self, alert):
        """The rubrics a notification of `alert` starts with, as prepared by
        _qs_prepared_rubrics from its dossiers (assembled now, as a preview, for the
        lots without one; the sending assembles them again)."""
        alert._qs_ensure_dossiers()
        return self._qs_prepared_rubrics(alert)

    @api.model
    def _qs_prepared_rubrics(self, alert):
        """The rubrics of a notification of `alert` as prepared from its lots and its
        latest dossiers: the identification of the products and lots, the description
        of the risk and the traceability information, then the values of its open
        recalls. The prefill and the sending (for a rubric the user left as prepared)
        both compose them here, so they compose them the same way; the prefill fields
        keep the identification and the traceability so composed."""
        traceability = self._qs_traceability_info(alert)
        identification = self._qs_product_identification(alert)
        values = {
            "product_identification": identification,
            "risk_description": alert.risk_description,
            "traceability_info": traceability,
        }
        # The values of its open recalls, asked once of them all, none included: the
        # localization that fills them combines every recall (none here).
        open_recalls = alert.recall_ids.filtered(lambda recall: recall.state == "open")
        values.update(open_recalls._qs_notification_values())
        values["identification_prefill"] = values["product_identification"]
        values["traceability_prefill"] = values["traceability_info"]
        return values

    def _qs_check_before_send(self):
        """Refuse the sending of an incomplete notification: no recipient, a rubric
        empty, a recipient without email address for a sending by email, or no proof
        of dispatch for a sending by another channel."""
        self.ensure_one()
        if not self.partner_ids:
            raise UserError(self.env._("A notification needs at least one recipient."))
        missing = [
            self._fields[name].get_description(self.env)["string"]
            for name in RUBRICS
            if not (self[name] or "").strip()
        ]
        if missing:
            raise UserError(
                self.env._(
                    "The notification cannot be sent without: %(rubrics)s.",
                    rubrics=", ".join(missing),
                )
            )
        if self.channel == "email":
            without = self.partner_ids.filtered(lambda partner: not partner.email)
            if without:
                raise UserError(
                    self.env._(
                        "These recipients have no email address: %(partners)s.",
                        partners=", ".join(without.mapped("display_name")),
                    )
                )
        elif not self.dispatch_file:
            raise UserError(
                self.env._(
                    "A notification sent by another channel than email needs its proof of "
                    "dispatch (registered letter receipt, hand delivery slip...)."
                )
            )

    def _qs_check_after_assembly(self, dossiers, values):
        """Refuse the sending on what is really sent, once its dossiers are assembled
        and before anything of it is written (the notification, its message, the
        emails, the print). `dossiers`: the dossiers just assembled, those the
        notification will carry. `values`: the values about to be written on it,
        read-only, among them the rubrics composed again from these dossiers when the
        user left them as prepared (a rubric he rewrote is the record's). Nothing here;
        a localization raises to refuse, and the whole sending rolls back, the new
        dossiers included."""
        self.ensure_one()

    # Actions

    @api.model
    def _qs_check_notify_right(self):
        """Notifying needs the group Recalls: Notification (implied by Manager and
        Executive); a storekeeper or a quality controller alone is refused."""
        if not self.env.su and not self.env.user.has_group(NOTIFICATION_GROUP):
            raise AccessError(
                self.env._(
                    "Only the notification deputies, the manager and the executive notify a "
                    "risk."
                )
            )

    def action_send(self):
        """Send the notification now: its times are frozen and it can no longer change.

        One notification per call: its emails leave during the call, so a failure of
        another notification of the same call would roll back the proof of emails
        already gone. No default of the caller's context reaches what the sending
        creates (the message, the emails, a new draft)."""
        self.ensure_one()
        self._qs_check_notify_right()
        # A dict replaces the context: `**` would keep the keys clean_context removes.
        # pylint: disable-next=context-overridden
        self.with_context(clean_context(self.env.context))._qs_send()
        return True

    def action_record_ack(self):
        self.ensure_one()
        self._qs_check_notify_right()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Acknowledgement of Receipt"),
            "res_model": "qs.lot.recall.notification.ack",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_notification_id": self.id},
        }

    def _qs_action_open(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Notification"),
            "res_model": self._name,
            "res_id": self.id,
            "views": [(False, "form")],
        }

    # Server side

    def _qs_send(self):
        """Everything is written while the notification is still a draft (the message,
        the emails, the proof), then it becomes sent: from then on it is closed."""
        self.ensure_one()
        if self.state != "draft":
            raise UserError(self.env._("This notification is already sent."))
        self._qs_check_before_send()
        alert = self.alert_id
        proof = self.with_context(**{PROOF_WRITE_KEY: PROOF_WRITE})
        # The dossiers sent are assembled now, whatever was assembled before (a preview).
        # The traceability rubric follows them, and the identification follows the
        # alert's lots, both composed again as prepared (_qs_prepared_rubrics), unless
        # the user rewrote it: then it is his text that leaves.
        prepared = (self.traceability_info or "").strip() == (
            self.traceability_prefill or ""
        ).strip()
        identification_prepared = (self.product_identification or "").strip() == (
            self.identification_prefill or ""
        ).strip()
        dossiers = alert._qs_assemble_dossiers(alert.lot_ids)
        values = {
            "date_known": alert.date_known,
            "date_sent": fields.Datetime.now(),
            "sender_id": self.env.uid,
            "dossier_ids": [Command.set(dossiers.ids)],
            "properties_snapshot": self.read(["properties"])[0]["properties"] or [],
        }
        if prepared or identification_prepared:
            rubrics = self._qs_prepared_rubrics(alert)
            if prepared:
                values["traceability_info"] = rubrics["traceability_info"]
                values["traceability_prefill"] = rubrics["traceability_prefill"]
            if identification_prepared:
                values["product_identification"] = rubrics["product_identification"]
                values["identification_prefill"] = rubrics["identification_prefill"]
        self._qs_check_after_assembly(dossiers, MappingProxyType(values))
        proof.write(values)
        content, kind = self.env["ir.actions.report"]._render_qweb_pdf(
            "qs_lot_recall.action_report_lot_recall_notification", self.ids
        )
        attachments = [(f"{alert.name.replace('/', '-')}-notification.{kind}", content)]
        if self.channel != "email":
            attachments.append(
                (
                    self.dispatch_filename or self.env._("proof-of-dispatch"),
                    self.dispatch_file.content,
                )
            )
        channel = dict(self._fields["channel"]._description_selection(self.env))[self.channel]
        body = Markup("<p>%s</p>") % self.env._(
            "Notification of the risk of alert %(alert)s sent by %(channel)s to %(partners)s.",
            alert=alert.name,
            channel=channel,
            partners=", ".join(self.partner_ids.mapped("display_name")),
        )
        # The record of the sending, with the printed notification (and the proof of
        # dispatch of another channel): a note, so that the recipients get the email
        # below and nothing else.
        message = self.message_post(
            body=body,
            subject=self.env._("Notification of a risk: %(alert)s", alert=alert.name),
            attachments=attachments,
            message_type="comment",
            subtype_xmlid="mail.mt_note",
            notify_skip_followers=True,
        )
        values = {"state": "sent"}
        if self.channel == "email":
            values.update(self._qs_send_emails(message, body))
        alert._qs_mark_notified(self.date_sent)
        proof.write(values)

    def _qs_send_emails(self, message, body):
        """One email to each recipient, at its own address, with the printed
        notification, sent now. Returns the proof values: the recipients an email
        left for and their addresses.

        mail.mail.send() records a failure on the mail (state "exception") instead of
        raising it, and a mail still outgoing has not left either: only a mail sent is
        a proof. When no email left, the sending is refused and rolled back: the
        notification stays a draft, its alert not notified, the deputies still
        alerted. When some left, an email cannot be recalled: the notification is
        sent, Mailed To keeps the recipients reached only, and the others get a new
        draft (_qs_follow_up_failed).

        The mail.mail records are deleted once read: the message and its attachments
        stay on the notification, under its rights and company, whereas an outgoing
        copy is readable by any administrator of any company."""
        self.ensure_one()
        recipients = self.partner_ids
        # sudo: mail.mail is open to administrators only; the sender's right to notify
        # and the recipients are checked above.
        mails = (
            self.env["mail.mail"]
            .sudo()
            .create(
                [
                    {
                        "mail_message_id": message.id,
                        "body_html": body,
                        "email_to": partner.email_formatted,
                        # Not deleted by the sending: its state is read below. A
                        # notification email: deleting it keeps the message.
                        "auto_delete": False,
                        "is_notification": True,
                    }
                    for partner in recipients
                ]
            )
        )
        for mail in mails:
            try:
                mail.send()
            except smtplib.SMTPServerDisconnected as error:
                # mail.mail.send() re-raises a lost SMTP session: one send per recipient
                # keeps the proof of the emails already gone; this one did not leave.
                mail.write({"state": "exception", "failure_reason": str(error)})
        pairs = list(zip(recipients, mails, strict=True))
        reached = self.env["res.partner"].union(
            *(partner for partner, mail in pairs if mail.state == "sent")
        )
        failures = "; ".join(
            f"{partner.display_name} ({mail.failure_reason or mail.state})"
            for partner, mail in pairs
            if mail.state != "sent"
        )
        if not reached:
            raise UserError(
                self.env._(
                    "The notification was not sent: no email could leave (%(failures)s). "
                    "Nothing is recorded; send it again once the mail server delivers.",
                    failures=failures,
                )
            )
        mails.unlink()
        if failures:
            self._qs_follow_up_failed(recipients - reached, failures)
        return {
            "mailed_partner_ids": [Command.set(reached.ids)],
            "mailed_emails": "\n".join(reached.mapped("email_formatted")),
        }

    def _qs_follow_up_failed(self, partners, failures):
        """Some emails of this notification left, others did not: the failures are
        posted on it, a new draft with the same content is prepared for `partners`
        and the sender gets an activity on the alert to send it."""
        self.ensure_one()
        draft = self.copy({"partner_ids": [Command.set(partners.ids)]})
        self.message_post(
            body=self.env._(
                "The email could not leave for %(failures)s. A new draft notification "
                "was prepared for them.",
                failures=failures,
            ),
            message_type="comment",
            subtype_xmlid="mail.mt_note",
            notify_skip_followers=True,
        )
        self.alert_id.activity_schedule(
            "mail.mail_activity_data_todo",
            user_id=self.env.uid,
            summary=self.env._(
                "Send again the notification of alert %(alert)s", alert=self.alert_id.name
            ),
            note=self.env._(
                "Not delivered to %(partners)s; the new draft is %(draft)s.",
                partners=", ".join(partners.mapped("display_name")),
                draft=draft.display_name,
            ),
        )
        return draft

    def _qs_record_ack(self, ack_date, ack_file, ack_filename):
        """Record the acknowledgement of receipt of a sent notification, once."""
        self.ensure_one()
        self._qs_check_notify_right()
        self.check_access("read")
        if self.state != "sent":
            raise UserError(self.env._("Only a sent notification is acknowledged."))
        if self.ack_date or self.ack_file:
            raise UserError(self.env._("The acknowledgement of a notification never changes."))
        if ack_date < self.date_sent or ack_date > fields.Datetime.now():
            raise UserError(
                self.env._(
                    "A notification is acknowledged after its sending and not in the future."
                )
            )
        # sudo: a sent notification is closed to every write (ir.access restriction); its
        # acknowledgement is the one addition allowed, checked above.
        self.sudo().with_context(**{PROOF_WRITE_KEY: PROOF_WRITE}).write(
            {"ack_date": ack_date, "ack_file": ack_file, "ack_filename": ack_filename}
        )

    @api.model
    def _qs_product_identification(self, alert):
        lines = []
        for lot in alert.lot_ids:
            text = self.env._(
                "%(product)s, lot %(lot)s", product=lot.product_id.display_name, lot=lot.name
            )
            if lot.ref:
                text += self.env._(" (supplier's lot %(ref)s)", ref=lot.ref)
            properties = lot._qs_recall_properties_text().get(lot.id)
            if properties:
                text += f"; {properties}"
            lines.append(text)
        return "\n".join(lines)

    @api.model
    def _qs_traceability_info(self, alert):
        lines = []
        for lot, dossier in alert._qs_latest_dossiers().items():
            uom = lot.product_id.uom_id

            def qty(value, uom=uom):
                return f"{formatLang(self.env, value, dp='Product Unit')} {uom.name}"

            lines.append(
                self.env._(
                    "Lot %(lot)s (dossier of %(date)s): received or produced %(received)s, "
                    "delivered net of returns %(delivered)s, in stock %(stock)s.",
                    lot=lot.name,
                    date=format_datetime(self.env, dossier.date, dt_format="short"),
                    received=qty(dossier.qty_received),
                    delivered=qty(dossier.qty_delivered),
                    stock=qty(dossier.qty_in_stock),
                )
            )
            upstream = dossier.upstream_line_ids
            if upstream.lot_id:
                lines.append(
                    self.env._(
                        "Lots consumed: %(lots)s.",
                        lots=", ".join(upstream.lot_id.mapped("name")),
                    )
                )
            if dossier.downstream_line_ids:
                lines.append(
                    self.env._(
                        "Lots produced: %(lots)s.",
                        lots=", ".join(dossier.downstream_line_ids.lot_id.mapped("name")),
                    )
                )
            suppliers = (
                upstream.partner_id
                | dossier.lot_line_ids.filtered(
                    lambda line: line.picking_id.location_id.usage == "supplier"
                ).partner_id
            )
            if suppliers:
                lines.append(
                    self.env._(
                        "Suppliers: %(partners)s.",
                        partners=", ".join(suppliers.mapped("display_name")),
                    )
                )
            for line in dossier.customer_line_ids:
                lines.append(
                    self.env._(
                        "Customer %(customer)s (%(address)s): lot %(lot)s, %(quantity)s.",
                        customer=line.partner_id.display_name,
                        address=line.partner_shipping_id.display_name,
                        lot=line.lot_id.name,
                        quantity=qty(line.quantity, line.uom_id),
                    )
                )
        return "\n".join(lines)

    def _qs_properties_lines(self):
        """The complementary fields as displayed, [(label, text)], for the print: as
        taken at the sending once sent, as they are while a draft."""
        self.ensure_one()
        if self.state == "sent":
            props = self.properties_snapshot or []
        else:
            props = self.read(["properties"])[0]["properties"] or []
        Lot = self.env["stock.lot"]
        lines = []
        for prop in props:
            text = Lot._qs_recall_property_text(prop)
            if text:
                lines.append((prop.get("string") or prop.get("name"), text))
        return lines
