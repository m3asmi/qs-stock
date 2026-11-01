from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import date_utils
from odoo.tools.misc import format_date


class L10nMaStockVatShortageWizard(models.TransientModel):
    """« TVA des manquants » (purchase and logistics specification MA-2 (c), D-3; tasks/
    FEAT-20-stock-valorise-ma-2.md): for the unjustified stock shortages of a period, the VAT really
    deducted on the entries that covered them, kept per shortage × entry × bill line
    (l10n_ma.stock.vat.shortage), and reversed by a draft entry the accountant validates (D5)."""

    _name = "l10n_ma.stock.vat.shortage.wizard"
    _description = "TVA des manquants de stock"
    _check_company_auto = True

    company_id = fields.Many2one(
        "res.company", string="Société", required=True,
        default=lambda self: self.env.company,
        domain=lambda self: [("id", "in", self.env.companies.ids), ("chart_template", "=", "ma")],
    )
    date_from = fields.Date(
        string="Du", required=True,
        default=lambda self: date_utils.start_of(fields.Date.context_today(self), "month"))
    date_to = fields.Date(
        string="Au", required=True,
        default=lambda self: date_utils.end_of(fields.Date.context_today(self), "month"))
    journal_id = fields.Many2one(
        "account.journal", string="Journal", check_company=True,
        compute="_compute_journal_id", store=True, readonly=False,
        domain="[('type', '=', 'general'), ('company_id', '=', company_id)]",
    )

    @api.depends("company_id")
    def _compute_journal_id(self):
        for wizard in self:
            company = wizard.company_id
            journal = self.env["account.chart.template"].with_company(company).ref(
                "general", raise_if_not_found=False) if company else None
            wizard.journal_id = journal or self.env["account.journal"].search(
                [("company_id", "=", company.id), ("type", "=", "general")], limit=1)

    def _l10n_ma_company(self):
        """The company, as superuser, once the user's right to it is checked: the computation reads
        stock moves, bills and cash basis entries the accounting manager may not read, for this
        company only (wizard/stock_closing_wizard.py)."""
        self.ensure_one()
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Seul un gestionnaire comptable reverse la TVA des manquants."))
        if self.company_id not in self.env.companies:
            raise AccessError(_("Vous ne pouvez reverser la TVA des manquants que d'une société à laquelle vous avez accès."))
        if self.company_id.chart_template != "ma":
            raise UserError(_("La TVA des manquants se reverse pour les sociétés au plan comptable marocain."))
        return self.company_id.sudo().with_company(self.company_id).with_context(
            allowed_company_ids=self.company_id.ids)

    def action_l10n_ma_prepare(self):
        """Compute the shortages of the period and open their draft entry, or say there is nothing to
        reverse."""
        company = self._l10n_ma_company()
        if self.date_from > self.date_to:
            raise UserError(_("La date de début de la période doit précéder sa date de fin."))
        if not self.journal_id or self.journal_id.type != "general" or self.journal_id.company_id != self.company_id:
            raise UserError(_("Choisissez un journal d'opérations diverses de la société."))
        journal = company.env["account.journal"].browse(self.journal_id.id)
        rows, entry = company.env["l10n_ma.stock.vat.shortage"]._l10n_ma_book(
            company, self.date_from, self.date_to, journal)
        if entry:
            return {
                "type": "ir.actions.act_window",
                "name": _("TVA des manquants"),
                "res_model": "account.move",
                "res_id": entry.id,
                "views": [(False, "form")],
                "target": "current",
            }
        if rows.filtered("issue"):
            # Nothing priced, so no entry carries the note: the flagged rows of this run are shown,
            # the only place they can be read (they have no entry to open them from).
            return {
                "type": "ir.actions.act_window",
                "name": _("Manquants à vérifier"),
                "res_model": "l10n_ma.stock.vat.shortage",
                "domain": [("id", "in", rows.ids)],
                "views": [(False, "list"), (False, "form")],
                "context": {"search_default_issue_set": 1},
                "target": "current",
            }
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "info",
                "title": _("TVA des manquants"),
                "message": _(
                    "Aucune TVA à reverser sur les manquants du %(start)s au %(end)s.",
                    start=format_date(self.env, self.date_from), end=format_date(self.env, self.date_to)),
                "sticky": False,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
