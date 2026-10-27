# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class QsLotRecallNotificationAck(models.TransientModel):
    _name = "qs.lot.recall.notification.ack"
    _description = "Acknowledgement of a Lot Recall Notification"

    notification_id = fields.Many2one(
        "qs.lot.recall.notification", required=True, readonly=True, ondelete="cascade"
    )
    ack_date = fields.Datetime(
        string="Acknowledged On", required=True, default=fields.Datetime.now
    )
    ack_file = fields.Binary(string="Acknowledgement", required=True)
    ack_filename = fields.Char()

    def action_confirm(self):
        self.ensure_one()
        self.notification_id._qs_record_ack(self.ack_date, self.ack_file, self.ack_filename)
        return {"type": "ir.actions.act_window_close"}
