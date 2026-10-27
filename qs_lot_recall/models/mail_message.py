# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models
from odoo.exceptions import UserError

from .qs_lot_recall_notification import UNLINK, UNLINK_KEY

NOTIFICATION_MODEL = "qs.lot.recall.notification"
# The fields mail itself updates on a posted message (Odoo 20.0): the Message-Id header
# written by mail.mail when the email leaves (mail/models/mail_mail.py:952, through
# _inherits), the delivery records of the message, and the pin (written in SQL,
# mail/models/mail_thread.py:3110, listed for a write through the ORM). Reading, starring
# and reactions live on other models (mail.notification, mail.message.reaction).
MAIL_TECHNICAL_FIELDS = frozenset({"message_id", "notification_ids", "pinned_at"})


class MailMessage(models.Model):
    _inherit = "mail.message"

    def write(self, vals):
        if set(vals) - MAIL_TECHNICAL_FIELDS:
            self._qs_check_not_recall_proof()
        return super().write(vals)

    def unlink(self):
        if self.env.context.get(UNLINK_KEY) is not UNLINK:
            self._qs_check_not_recall_proof()
        return super().unlink()

    def _qs_check_not_recall_proof(self):
        """The messages of a sent notification of a risk, the one that carried it
        included, are evidence: nobody changes or deletes them, the superuser included;
        they only follow the notification the superuser deletes."""
        # sudo: the model and record of a message the user may not read still decide.
        ids = [
            message.res_id
            for message in self.sudo()
            if message.model == NOTIFICATION_MODEL and message.res_id
        ]
        if ids and self.env[NOTIFICATION_MODEL].sudo().search_count(
            [("id", "in", ids), ("state", "=", "sent")], limit=1
        ):
            raise UserError(
                self.env._("The messages of a sent notification cannot be modified.")
            )
