# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import ValidationError

NOTIFICATION_GROUP = "qs_lot_recall.group_lot_recall_notification"


class ResCompany(models.Model):
    _inherit = "res.company"

    qs_recall_notification_partner_ids = fields.Many2many(
        "res.partner",
        "qs_lot_recall_company_notification_partner_rel",
        "company_id",
        "partner_id",
        string="Default Notification Recipients",
        help="Recipients a new notification of a risk starts with (authorities, customers...).",
    )
    qs_recall_notification_properties_definition = fields.PropertiesDefinition(
        string="Notification Properties",
        help="Complementary fields of the notifications of a risk of the company.",
    )
    qs_recall_deputy_delay = fields.Integer(
        string="Internal Notification Delay (Hours)",
        default=0,
        help="Hours after the time a risk became known after which the deputies get an "
        "activity on an alert not notified yet; 0 for none. It never replaces the duty to "
        "notify at once.",
    )
    qs_recall_deputy_ids = fields.Many2many(
        "res.users",
        "qs_lot_recall_company_deputy_rel",
        "company_id",
        "user_id",
        string="Notification Deputies",
        help="Users of the group Recalls: Notification alerted when the internal delay is over.",
    )

    @api.constrains("qs_recall_deputy_delay")
    def _check_qs_recall_deputy_delay(self):
        if any(company.qs_recall_deputy_delay < 0 for company in self):
            raise ValidationError(
                self.env._("The internal notification delay cannot be negative.")
            )

    @api.constrains("qs_recall_deputy_ids")
    def _check_qs_recall_deputy_ids(self):
        for company in self:
            for user in company.qs_recall_deputy_ids:
                if not user.has_group(NOTIFICATION_GROUP) or company not in user.company_ids:
                    raise ValidationError(
                        self.env._(
                            "%(user)s cannot be a notification deputy of %(company)s: a deputy "
                            "belongs to the group Recalls: Notification and to the company.",
                            user=user.display_name,
                            company=company.display_name,
                        )
                    )
