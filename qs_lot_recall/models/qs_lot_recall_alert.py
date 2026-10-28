# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from datetime import timedelta

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .res_company import NOTIFICATION_GROUP

# Private markers: Python objects put in the context by this module only. A client's
# context comes from JSON and can never hold them.
ALERT_WRITE_KEY = "qs_lot_recall_alert_write"
ALERT_WRITE = object()
# Set by the sending of a notification only (_qs_mark_notified), superuser included.
NOTIFIED_KEY = "qs_lot_recall_alert_notified"
NOTIFIED = object()
NOTIFIED_FIELDS = frozenset({"notified", "date_notified"})

SOURCE_TYPES = [
    ("lot", "Lot"),
    ("external", "External Information"),
    ("document", "Document"),
]


class QsLotRecallAlert(models.Model):
    _name = "qs.lot.recall.alert"
    _description = "Lot Recall Alert"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "date_known desc, id desc"
    _check_company_auto = True

    # Written by the server only (create, assembly, cron), never by a client.
    _qs_server_fields = frozenset({"name", "user_id", "dossier_ids", "deputies_alerted"})

    name = fields.Char(string="Reference", readonly=True, copy=False, default="/")
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        index=True,
        default=lambda self: self.env.company,
        tracking=True,
    )
    lot_ids = fields.Many2many(
        "stock.lot",
        "qs_lot_recall_alert_lot_rel",
        "alert_id",
        "lot_id",
        string="Lots",
        check_company=True,
        tracking=True,
    )
    date_known = fields.Datetime(
        string="Known Since",
        required=True,
        default=fields.Datetime.now,
        tracking=True,
        help="When the risk became known; never in the future. It cannot change once the "
        "alert is notified.",
    )
    user_id = fields.Many2one(
        "res.users",
        string="Author",
        required=True,
        readonly=True,
        default=lambda self: self.env.user,
    )
    risk_description = fields.Text(required=True, tracking=True)
    source_type = fields.Selection(
        SOURCE_TYPES, string="Source", required=True, default="lot", tracking=True
    )
    source_info = fields.Text(
        string="External Information",
        help="Where the information came from (an authority, a supplier, the press...).",
    )
    source_ref = fields.Reference(
        selection="_qs_source_model_selection",
        string="Source Document",
        help="The document of another module the alert comes from.",
    )
    dossier_ids = fields.Many2many(
        "qs.lot.recall.dossier",
        "qs_lot_recall_alert_dossier_rel",
        "alert_id",
        "dossier_id",
        string="Traceability Dossiers",
        readonly=True,
        copy=False,
        check_company=True,
    )
    affected_lot_ids = fields.Many2many(
        "stock.lot", string="Affected Lots", compute="_compute_affected"
    )
    supplier_ids = fields.Many2many(
        "res.partner", string="Affected Suppliers", compute="_compute_affected"
    )
    customer_ids = fields.Many2many(
        "res.partner", string="Affected Customers", compute="_compute_affected"
    )
    notification_ids = fields.One2many(
        "qs.lot.recall.notification",
        "alert_id",
        string="Notifications",
        groups=NOTIFICATION_GROUP,
    )
    # Written by the sending of a notification only, never reset (_qs_mark_notified).
    notified = fields.Boolean(
        readonly=True,
        copy=False,
        help="A notification of the alert was sent.",
    )
    date_notified = fields.Datetime(string="First Notified On", readonly=True, copy=False)
    recall_ids = fields.One2many("qs.lot.recall", "alert_id", string="Recalls", readonly=True)
    deputies_alerted = fields.Boolean(
        readonly=True,
        copy=False,
        help="The deputies got their activity, the internal delay being over.",
    )

    @api.depends("dossier_ids", "lot_ids")
    def _compute_affected(self):
        for alert in self:
            lines = alert.dossier_ids.line_ids
            receipts = lines.filtered(
                lambda line: line.direction == "upstream"
                or (line.direction == "lot" and line.picking_id.location_id.usage == "supplier")
            )
            alert.affected_lot_ids = alert.lot_ids | lines.lot_id
            alert.supplier_ids = receipts.partner_id
            alert.customer_ids = lines.filtered(
                lambda line: line.direction == "customer"
            ).partner_id

    @api.constrains("date_known")
    def _check_date_known(self):
        now = fields.Datetime.now()
        if any(alert.date_known > now for alert in self):
            raise ValidationError(self.env._("A risk cannot become known in the future."))

    @api.constrains("lot_ids")
    def _check_lot_ids(self):
        if any(not alert.lot_ids for alert in self):
            raise ValidationError(self.env._("An alert concerns at least one lot."))

    @api.constrains("source_type", "source_info", "source_ref")
    def _check_source(self):
        for alert in self:
            if alert.source_type == "external" and not (alert.source_info or "").strip():
                raise ValidationError(
                    self.env._("An alert from external information says where it came from.")
                )
            if alert.source_type == "document":
                alert._qs_check_source_document()

    def _qs_check_source_document(self):
        """The source document exists, is of a model the alerts accept and belongs to
        the company of the alert. Constraints run as superuser: the read access of the
        user is checked by create and write (_qs_check_source_access)."""
        self.ensure_one()
        document = self.source_ref
        if not document:
            raise ValidationError(self.env._("An alert from a document names that document."))
        if document._name not in self._qs_source_models():
            raise ValidationError(
                self.env._("An alert cannot come from a %(model)s.", model=document._description)
            )
        company = document["company_id"] if "company_id" in document._fields else False
        if company and company != self.company_id:
            raise ValidationError(
                self.env._(
                    "The source document belongs to %(company)s, not to the company of the "
                    "alert.",
                    company=company.display_name,
                )
            )

    def _qs_check_source_access(self):
        """Read with the rights of the user: a document he cannot read is never linked.
        Called by create and write, in the user's environment (never in a constraint,
        which runs as superuser)."""
        for alert in self:
            if alert.source_type == "document" and alert.source_ref:
                alert.source_ref.with_env(self.env).check_access("read")

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                self._qs_check_server_fields(vals)
                # The author is the user who records the alert.
                vals["user_id"] = self.env.uid
        sequence = self.env["ir.sequence"]
        for vals in vals_list:
            if vals.get("name", "/") == "/":
                vals["name"] = sequence.next_by_code("qs.lot.recall.alert") or "/"
        alerts = super().create(vals_list)
        # Checked on the records created, not on the values: the context's default_*
        # keys reach the record without being in the values. Superuser included.
        alerts._qs_check_born_clean()
        # Constraints run only on the fields given or defaulted: an alert created
        # without lot_ids would skip _check_lot_ids.
        alerts._check_lot_ids()
        alerts.lot_ids.check_access("read")
        alerts._qs_check_source_access()
        return alerts

    def _qs_check_born_clean(self):
        context = self.env.context
        server = context.get(ALERT_WRITE_KEY) is ALERT_WRITE
        sending = context.get(NOTIFIED_KEY) is NOTIFIED
        for alert in self:
            if (
                (not server and (alert.dossier_ids or alert.deputies_alerted))
                or (not sending and (alert.notified or alert.date_notified))
            ):
                raise AccessError(
                    self.env._(
                        "An alert is created without dossiers, deputy activity nor "
                        "notification."
                    )
                )

    def write(self, vals):
        if NOTIFIED_FIELDS.intersection(vals):
            # Superuser included: only the sending marks an alert notified, never back.
            self._qs_check_notified_write(vals)
        if not self.env.su:
            self._qs_check_server_fields(vals)
            if "company_id" in vals and any(
                alert.company_id.id != vals["company_id"] for alert in self
            ):
                raise UserError(self.env._("The company of an alert never changes."))
            if "date_known" in vals and any(alert.notified for alert in self):
                raise UserError(
                    self.env._(
                        "The time the risk became known cannot change once the alert is notified."
                    )
                )
        result = super().write(vals)
        if "lot_ids" in vals:
            self.lot_ids.check_access("read")
        if {"source_type", "source_ref"}.intersection(vals):
            self._qs_check_source_access()
        return result

    @api.model
    def _qs_check_server_fields(self, vals):
        if self._qs_server_fields.intersection(vals) and (
            self.env.context.get(ALERT_WRITE_KEY) is not ALERT_WRITE
        ):
            raise AccessError(
                self.env._(
                    "The reference, author, dossiers and deputy activity of an alert are set "
                    "by the server only."
                )
            )

    def _qs_check_notified_write(self, vals):
        if self.env.context.get(NOTIFIED_KEY) is not NOTIFIED:
            raise AccessError(
                self.env._("An alert is marked notified by the sending of a notification only.")
            )
        if not vals.get("notified", True) or (
            "date_notified" in vals
            and any(
                alert.date_notified and alert.date_notified != vals["date_notified"]
                for alert in self
            )
        ):
            raise UserError(self.env._("A notified alert stays notified, from its first sending."))

    def _qs_mark_notified(self, date_sent):
        """Mark the alert notified by a notification sent at `date_sent`; the first
        sending gives the date."""
        self.ensure_one()
        if not self.notified:
            self.with_context(**{NOTIFIED_KEY: NOTIFIED}).write(
                {"notified": True, "date_notified": date_sent}
            )

    @api.ondelete(at_uninstall=False)
    def _unlink_except_notified(self):
        """A notified alert is the evidence of the time a risk became known: it is never
        deleted, whoever asks, the superuser included. Its sent notifications are read
        as well, in case the flag were ever lost."""
        # sudo: a sent notification the user cannot read protects the alert too.
        sent = self.env["qs.lot.recall.notification"].sudo().search_count(
            [("alert_id", "in", self.ids), ("state", "=", "sent")], limit=1
        )
        if sent or any(alert.notified for alert in self):
            raise UserError(self.env._("A notified alert cannot be deleted."))

    @api.ondelete(at_uninstall=False)
    def _unlink_except_recalled(self):
        """The alert a recall was opened from is never deleted, whoever asks."""
        # sudo: a recall the user cannot read protects the alert too.
        if self.env["qs.lot.recall"].sudo().search_count(
            [("alert_id", "in", self.ids)], limit=1
        ):
            raise UserError(self.env._("An alert a recall was opened from cannot be deleted."))

    # Extension points

    @api.model
    def _qs_source_models(self):
        """Models a document can be the source of an alert from (a complaint, a
        nonconformity...). A module adds its model by extending this method; none here,
        so the alert depends on no such module."""
        return []

    @api.model
    def _qs_source_model_selection(self):
        return [
            (model, self.env["ir.model"]._get(model).name)
            for model in self._qs_source_models()
            if model in self.env
        ]

    # Actions

    def action_assemble_dossiers(self):
        """Assemble now the traceability dossier of each lot of the alert and link it."""
        self.ensure_one()
        self._qs_assemble_dossiers(self.lot_ids)
        return self.action_open_dossiers()

    def action_open_dossiers(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "qs_lot_recall.qs_lot_recall_dossier_action"
        )
        action["domain"] = [("id", "in", self.dossier_ids.ids)]
        return action

    def action_notify(self):
        """Prepare a notification of the risk, before or without any recall."""
        self.ensure_one()
        self.env["qs.lot.recall.notification"]._qs_check_notify_right()
        notification = self.env["qs.lot.recall.notification"].create({"alert_id": self.id})
        return notification._qs_action_open()

    def action_open_recall(self):
        """Open a recall of the alert's lots not recalled yet (Recalls: Manager)."""
        self.ensure_one()
        recall = self.env["qs.lot.recall"].create({"alert_id": self.id})
        return recall._qs_action_open()

    def action_open_recalls(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id("qs_lot_recall.qs_lot_recall_action")
        action["domain"] = [("alert_id", "=", self.id)]
        return action

    def action_open_notifications(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "qs_lot_recall.qs_lot_recall_notification_action"
        )
        action["domain"] = [("alert_id", "=", self.id)]
        action["context"] = {"create": False}
        return action

    # Server side

    def _qs_assemble_dossiers(self, lots):
        """Assemble the dossier of each of `lots` with the rights of the user, in the
        company of the alert, and link them to it. Returns the dossiers."""
        self.ensure_one()
        Dossier = self.env["qs.lot.recall.dossier"].with_company(self.company_id)
        dossiers = Dossier.browse()
        for lot in lots:
            dossiers |= Dossier._qs_assemble(lot)
        self.with_context(**{ALERT_WRITE_KEY: ALERT_WRITE}).write(
            {"dossier_ids": [Command.link(dossier.id) for dossier in dossiers]}
        )
        return dossiers

    def _qs_ensure_dossiers(self):
        """Assemble the dossier of each lot of the alert that has none yet."""
        self.ensure_one()
        missing = self.lot_ids - self.dossier_ids.lot_id
        if missing:
            self._qs_assemble_dossiers(missing)

    def _qs_latest_dossiers(self):
        """The last dossier assembled for each lot of the alert, by lot; a lot removed
        from the alert is left out."""
        self.ensure_one()
        latest = {}
        for dossier in self.dossier_ids.sorted(lambda item: (item.date, item.id)):
            if dossier.lot_id in self.lot_ids:
                latest[dossier.lot_id] = dossier
        return latest

    @api.model
    def _qs_due_alerts_domain(self):
        return [
            ("notified", "=", False),
            ("deputies_alerted", "=", False),
            ("company_id.qs_recall_deputy_delay", ">", 0),
        ]

    @api.model
    def _cron_qs_alert_deputies(self):
        """Give each deputy of the company an activity on every alert not notified
        whose internal delay, counted from the time the risk became known, is over;
        once per alert."""
        now = fields.Datetime.now()
        alerts = self.search(self._qs_due_alerts_domain()).filtered(
            lambda alert: alert.date_known
            + timedelta(hours=alert.company_id.qs_recall_deputy_delay)
            <= now
        )
        for alert in alerts:
            alert._qs_alert_deputies()

    def _qs_alert_deputies(self):
        self.ensure_one()
        company = self.company_id
        deputies = company.qs_recall_deputy_ids.filtered(
            lambda user: user.has_group(NOTIFICATION_GROUP) and company in user.company_ids
        )
        if not deputies:
            # Nobody to alert yet: a deputy named later still gets the activity.
            return
        for deputy in deputies:
            self.activity_schedule(
                "mail.mail_activity_data_todo",
                user_id=deputy.id,
                summary=self.env._("Notify the risk of alert %(alert)s", alert=self.name),
                note=self.env._(
                    "The internal delay of %(hours)s hours is over and the alert is not "
                    "notified yet.",
                    hours=company.qs_recall_deputy_delay,
                ),
            )
        self.with_context(**{ALERT_WRITE_KEY: ALERT_WRITE}).write({"deputies_alerted": True})
