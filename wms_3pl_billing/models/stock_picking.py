# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

from ._evidence_capability import (
    has_contract_alert_capability,
    with_contract_alert_capability,
)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    wms_contract_alert_state = fields.Selection(
        [("pending", "Pending digest"), ("sent", "Included in digest")],
        string="Reception without owner contract",
        readonly=True,
        copy=False,
        help="Set when a 3PL reception is validated without a contract covering "
        "its owner and local validation date. The note remains in the chatter.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if (
            "default_wms_contract_alert_state" in self.env.context
            or any("wms_contract_alert_state" in vals for vals in vals_list)
        ):
            raise AccessError(_("Only reception validation can set a contract alert."))
        # Odoo applies ir.default after this override. Supplying False for
        # every new picking prevents a user's persisted default from skipping
        # the validation check and its note.
        return super().create([
            dict(vals, wms_contract_alert_state=False) for vals in vals_list
        ])

    def write(self, vals):
        if (
            "wms_contract_alert_state" in vals
            and not has_contract_alert_capability(self)
        ):
            raise AccessError(
                _("Only reception validation or its digest can update a contract alert.")
            )
        return super().write(vals)

    def _wms_contract_alert_eligible(self):
        """The transfer is a new 3PL reception, not a return or release."""
        self.ensure_one()
        return bool(
            self.state == "done"
            and self.picking_type_code == "incoming"
            and self.company_id.wms_3pl
            and self.owner_id
            and not self.return_id
            and not (
                "wms_quarantine_pallet_id" in self._fields
                and self.wms_quarantine_pallet_id
            )
        )

    def _wms_owner_has_contract_on(self, day):
        """Use the billing bounds for this owner's active company contracts."""
        self.ensure_one()
        # A receiving operator may not read contracts. The explicit owner and
        # company domain prevents sudo from accepting another client's cover.
        contracts = self.env["contract.contract"].sudo().with_context(
            active_test=True
        ).search([
            ("partner_id", "=", self.owner_id.id),
            ("company_id", "=", self.company_id.id),
        ])
        for contract in contracts:
            storage_lines = contract._wms_billable_contract_lines(contract).filtered(
                lambda line: line.qty_type in ("wms_storage", "wms_forfait")
            )
            if not storage_lines:
                continue
            start, end = contract._wms_billing_bounds(contract)
            if (not start or start <= day) and (not end or day <= end):
                return True
        return False

    def _action_done(self):
        result = super()._action_done()
        for picking in self.filtered(lambda record: record._wms_contract_alert_eligible()):
            if picking.wms_contract_alert_state:
                continue
            # The validation instant is stored in UTC by stock; the business
            # day belongs to the warehouse company, including cron users.
            company_tz = picking.company_id.tz or "UTC"
            local_day = fields.Datetime.context_timestamp(
                picking.with_context(tz=company_tz), picking.date_done
            ).date()
            if picking._wms_owner_has_contract_on(local_day):
                continue
            with_contract_alert_capability(picking).write(
                {"wms_contract_alert_state": "pending"}
            )
            picking.message_post(
                subject="3PL reception without owner contract",
                body=_(
                    "Owner %(owner)s has no storage contract covering the "
                    "reception date %(date)s.",
                    owner=picking.owner_id.display_name,
                    date=fields.Date.to_string(local_day),
                ),
                subtype_xmlid="mail.mt_note",
            )
        return result

    @api.model
    def _cron_wms_contract_alert_digest(self):
        """Queue one mail per company for pending alerts, then mark them sent."""
        mails = self.env["mail.mail"]
        pickings = self.search([
            ("wms_contract_alert_state", "=", "pending"),
            ("company_id.wms_3pl", "=", True),
            ("state", "=", "done"),
        ], order="company_id, date_done, id")
        for company, company_pickings in pickings.grouped("company_id").items():
            # The shared Inventory setting is filtered to internal contacts
            # whose users may all access this company. No fallback recipient.
            company_model = self.with_company(company)
            configured = company_model._wms_missing_value_configured_recipients()
            recipients = company_model._wms_missing_value_company_partners(
                configured
            ).filtered("email")
            if not recipients:
                continue
            rows = Markup("").join(
                Markup("<li>%s — %s — %s</li>") % (
                    picking.name,
                    picking.owner_id.display_name,
                    fields.Datetime.context_timestamp(
                        picking.with_context(tz=company.tz or "UTC"),
                        picking.date_done,
                    ).date().isoformat(),
                )
                for picking in company_pickings
            )
            mail = self.env["mail.mail"].sudo().with_company(company).create({
                "subject": _("3PL receptions without owner contract: %s", len(company_pickings)),
                "body_html": Markup("<p>%s</p><ul>%s</ul>") % (
                    _("These completed receptions have no covering owner contract:"),
                    rows,
                ),
                "recipient_ids": [(6, 0, recipients.ids)],
                "auto_delete": False,
            })
            # Queueing and the transition share one transaction; if either
            # fails, neither persists. No SMTP call occurs in this method.
            with_contract_alert_capability(company_pickings).write(
                {"wms_contract_alert_state": "sent"}
            )
            mails |= mail
        return mails

    @api.depends("wms_pallet_ids.risk_coverage_amount")
    def _compute_wms_montant_assurance(self):
        """L'assurance estimée suit la couverture de ses palettes, que la
        facturation recalcule au taux du contrat sans toucher leur valeur
        déclarée : ``wms_reception_valuation``, qui ne dépend pas de ce
        module, ne peut pas nommer ce champ dans ses dépendances."""
        return super()._compute_wms_montant_assurance()
