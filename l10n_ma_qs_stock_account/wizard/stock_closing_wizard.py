from odoo import _, fields, models
from odoo.exceptions import AccessError, UserError

INVENTORY_REPORT = "l10n_ma_qs_stock_account.action_report_closing_inventory"
CANDIDATES_REPORT = "l10n_ma_qs_stock_account.action_report_depreciation_candidates"


class L10nMaStockClosingWizard(models.TransientModel):
    """Detailed inventory of the stock at a date (CGI art. 145-II) and depreciation candidates
    (D-5). Once the stock closing of that date is posted and the inventory equals the ledger
    balance of each stock account, it is final: its PDF is attached to that closing entry at the
    first print and reprinted as it is afterwards (loi 9-88 art. 22); otherwise it is printed as
    provisional, with the gap once the closing is posted, and kept nowhere."""

    _name = "l10n_ma.stock.closing.wizard"
    _description = "Inventaire détaillé du stock et candidats à dépréciation"

    company_id = fields.Many2one(
        "res.company", string="Société", required=True,
        default=lambda self: self.env.company,
        domain=lambda self: [("id", "in", self.env.companies.ids), ("chart_template", "=", "ma")],
    )
    date = fields.Date(string="Date de l'inventaire", required=True, default=fields.Date.context_today)

    def _l10n_ma_company(self):
        """The company, as superuser, once the user's right to it is checked: computing reads stock
        moves, valuation and lot decisions that an accountant may not read, for this company only."""
        self.ensure_one()
        user = self.env.user
        if not (user.has_group("account.group_account_user") or user.has_group("account.group_account_manager")):
            raise AccessError(_("L'inventaire détaillé du stock est réservé aux comptables."))
        if self.company_id not in self.env.companies:
            raise AccessError(_("Vous ne pouvez établir l'inventaire que d'une société à laquelle vous avez accès."))
        if self.company_id.chart_template != "ma":
            raise UserError(_("L'inventaire détaillé couvre les sociétés au plan comptable marocain."))
        return self.company_id.sudo().with_company(self.company_id).with_context(
            allowed_company_ids=self.company_id.ids)

    def _l10n_ma_inventory_anchor(self, company):
        """The posted entry that holds the inventory of the date: its stock closing."""
        return company._l10n_ma_stock_closing_move(self.date)

    def _l10n_ma_inventory_data(self):
        """The detailed inventory, as the report prints it (the QWeb template calls this method, also
        through /report/html): refused while a family stays at standard cost, and once its PDF is
        archived on the closing, which only the PDF rendering gives back as it is
        (models/ir_actions_report.py)."""
        company = self._l10n_ma_company()
        company._l10n_ma_stock_check_no_standard_family()
        closing = self._l10n_ma_inventory_anchor(company)
        if closing and company._l10n_ma_stock_inventory_attachment(closing):
            raise UserError(_(
                "L'inventaire détaillé de la clôture %(closing)s est archivé : réimprimez-le par le bouton "
                "« Imprimer l'inventaire », qui le rend tel quel.", closing=closing.name))
        return self._l10n_ma_inventory_values(company, closing)

    def _l10n_ma_inventory_values(self, company, closing):
        """Groups per account with their lines and value; once the closing of the date is posted,
        the ledger balance of each account and the gap, every CGNC stock account (31…) holding a
        balance included, a former one too. It is final only then and without gap (invariant 6)."""
        lines = company._l10n_ma_closing_inventory_lines(self.date)
        accounts = company.env["account.account"].union([line["account"] for line in lines])
        ledger = {}
        if closing:
            accounts |= company._l10n_ma_stock_stock_accounts()
            ledger = company._l10n_ma_stock_ledger(accounts, self.date)
            accounts = accounts.filtered(
                lambda a: a in ledger and not company.currency_id.is_zero(ledger[a])
                or any(line["account"] == a for line in lines))
        currency = company.currency_id
        groups = []
        for account in accounts.sorted(lambda a: a.code or ""):
            account_lines = sorted(
                (line for line in lines if line["account"] == account),
                key=lambda line: (line["product"].display_name, line["lot"].name or "", line["location"].complete_name),
            )
            value = currency.round(sum(line["value"] for line in account_lines))
            balance = currency.round(ledger.get(account, 0.0))
            groups.append({
                "account": account, "lines": account_lines, "value": value,
                "ledger": balance, "gap": currency.round(value - balance),
            })
        value = currency.round(sum(group["value"] for group in groups))
        balance = currency.round(sum(group["ledger"] for group in groups))
        gap = currency.round(value - balance)
        return {
            "company": company,
            "date": self.date,
            "final": bool(closing) and all(currency.is_zero(group["gap"]) for group in groups),
            "closing": closing,
            "groups": groups,
            "value": value,
            "ledger": balance,
            "gap": gap,
        }

    def _l10n_ma_candidates_data(self):
        company = self._l10n_ma_company()
        return {
            "company": company,
            "date": self.date,
            "dormant_days": company.l10n_ma_stock_dormant_days,
            "lines": company._l10n_ma_depreciation_candidates(self.date),
        }

    def _l10n_ma_inventory_state(self):
        """(company, closing, attachment, final) of the detailed inventory: the closing of the date,
        the PDF archived on it, and whether the inventory is final and still to archive."""
        company = self._l10n_ma_company()
        company._l10n_ma_stock_check_no_standard_family()
        closing = self._l10n_ma_inventory_anchor(company)
        if not closing:
            return company, closing, self.env["ir.attachment"], False
        attachment = company._l10n_ma_stock_inventory_attachment(closing)
        final = not attachment and self._l10n_ma_inventory_values(company, closing)["final"]
        return company, closing, attachment, final

    def _l10n_ma_archive_inventory(self, company, closing, pdf):
        # sudo: the attachment of a posted entry is written by the rendering only, read by whoever
        # reads the entry; it is the inventory as rendered the first time.
        return self.env["ir.attachment"].sudo().create({
            "name": company._l10n_ma_stock_inventory_name(self.date),
            "raw": pdf,
            "mimetype": "application/pdf",
            "res_model": "account.move",
            "res_id": closing.id,
            "company_id": self.company_id.id,
        })

    def action_print_inventory(self):
        self.ensure_one()
        company, closing, attachment, final = self._l10n_ma_inventory_state()
        if not (attachment or final):
            # before the closing, or a gap with the ledger: provisional, showing it, kept nowhere
            return self.env.ref(INVENTORY_REPORT).report_action(self)
        if not attachment:
            # the rendering archives it (models/ir_actions_report.py)
            report = self.env["ir.actions.report"].with_context(force_report_rendering=True)
            report._render_qweb_pdf(INVENTORY_REPORT, self.ids)
            attachment = company._l10n_ma_stock_inventory_attachment(closing)
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}?download=true",
            "target": "self",
        }

    def action_print_candidates(self):
        self.ensure_one()
        self._l10n_ma_company()
        return self.env.ref(CANDIDATES_REPORT).report_action(self)
