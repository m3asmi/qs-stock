from datetime import datetime, time

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import formatLang
from odoo.tools.misc import format_date

from odoo.addons.qs_lot_hold.models.stock_lot import cursor_marker

from ..models.res_company import METHOD_CHANGE_KEY, REVALUATION_DATE_KEY

METHODS = [
    ("average", "Coût moyen pondéré (CMUP)"),
    ("fifo", "Premier entré, premier sorti (FIFO)"),
]
SCOPES = [
    ("category", "Catégorie d'articles"),
    ("company", "Société (familles sans méthode propre)"),
    ("product", "Article changé de catégorie"),
]


class L10nMaStockCostMethodWizard(models.TransientModel):
    """The one way to change a cost method once moves are done (decision D6, loi 9-88 art. 13): an
    effective date after the last stock closing, the impact computed and shown (value before and
    after, gap, valuation cancelled and replayed from that date), a justification for the ETIC
    (table A3), then the change, posted on the record it concerns."""

    _name = "l10n_ma.stock.cost.method.wizard"
    _description = "Changement de méthode de coût du stock"

    company_id = fields.Many2one(
        "res.company", string="Société", required=True,
        default=lambda self: self.env.company,
        domain=lambda self: [("id", "in", self.env.companies.ids), ("chart_template", "=", "ma")],
    )
    currency_id = fields.Many2one(related="company_id.currency_id")
    scope = fields.Selection(SCOPES, string="Portée", required=True, default="category")
    categ_id = fields.Many2one("product.category", string="Catégorie d'articles")
    product_tmpl_id = fields.Many2one(
        "product.template", string="Article", domain="[('company_id', 'in', [False, company_id])]")
    new_categ_id = fields.Many2one("product.category", string="Nouvelle catégorie")
    cost_method = fields.Selection(METHODS, string="Nouvelle méthode")
    current_method = fields.Char(string="Méthode actuelle", compute="_compute_current_method")
    date_effect = fields.Date(string="Date d'effet")
    justification = fields.Text(
        string="Justification (ETIC, tableau A3)",
        help="Reprise dans le message posté ; à reporter dans l'état des changements de méthodes.")
    value_before = fields.Monetary(string="Valeur avant", readonly=True)
    value_after = fields.Monetary(string="Valeur après", readonly=True)
    value_gap = fields.Monetary(string="Écart", readonly=True)
    revalued_count = fields.Integer(string="Sorties revalorisées", readonly=True)
    impact_key = fields.Char(readonly=True)
    impact_ready = fields.Boolean(compute="_compute_impact_ready")

    @api.depends("scope", "categ_id", "product_tmpl_id", "company_id")
    def _compute_current_method(self):
        labels = dict(self.env["product.category"]._fields["property_cost_method"]._description_selection(self.env))
        for wizard in self:
            method = wizard._l10n_ma_methods()[0] if wizard.company_id else False
            wizard.current_method = labels.get(method, "")

    @api.depends("impact_key", "scope", "categ_id", "product_tmpl_id", "new_categ_id", "cost_method",
                 "date_effect", "company_id")
    def _compute_impact_ready(self):
        for wizard in self:
            wizard.impact_ready = bool(wizard.impact_key) and wizard.impact_key == wizard._l10n_ma_key()

    def _l10n_ma_key(self):
        return "|".join(str(value) for value in (
            self.company_id.id, self.scope, self.categ_id.id, self.product_tmpl_id.id,
            self.new_categ_id.id, self.cost_method, self.date_effect,
        ))

    def _l10n_ma_methods(self):
        """(current method, new method) in the company."""
        company = self.company_id.sudo()
        if self.scope == "product":
            template = self.product_tmpl_id.with_company(company)
            new = self.new_categ_id.with_company(company).sudo().property_cost_method or company.cost_method
            return template.cost_method, self.new_categ_id and new
        if self.scope == "company":
            return company.cost_method, self.cost_method
        return self.categ_id.with_company(company).sudo().property_cost_method, self.cost_method

    def _l10n_ma_products(self):
        """The goods of the company whose method the change replaces."""
        company = self.company_id.sudo()
        domain = company._l10n_ma_stock_goods_domain()
        if self.scope == "product":
            domain += [("product_tmpl_id", "=", self.product_tmpl_id.id)]
        elif self.scope == "company":
            return company._l10n_ma_stock_company_method_products()
        else:
            domain += [("categ_id", "=", self.categ_id.id)]
        return self.env["product.product"].sudo().with_company(company).with_context(active_test=False).search(domain)

    def _l10n_ma_start(self):
        return datetime.combine(self.date_effect, time.min)

    def _l10n_ma_check(self):
        self.ensure_one()
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Seul le responsable comptable change la méthode de coût du stock."))
        company = self.company_id
        if company not in self.env.companies or company.chart_template != "ma":
            raise AccessError(_("Choisissez une société au plan marocain à laquelle vous avez accès."))
        required = {"category": self.categ_id, "company": True, "product": self.product_tmpl_id and self.new_categ_id}
        if not required[self.scope] or (self.scope != "product" and not self.cost_method):
            raise UserError(_("Indiquez ce qui change : la catégorie ou l'article, et la nouvelle méthode."))
        current, new = self._l10n_ma_methods()
        if current == new:
            raise UserError(_("La méthode de coût ne change pas."))
        if self.scope == "product":
            if self.product_tmpl_id.company_id not in (company.browse(), company):
                raise UserError(_("Choisissez un article de la société %(company)s, ou partagé entre les sociétés.",
                                  company=company.name))
            self._l10n_ma_check_shared_product()
        if not self.date_effect:
            raise UserError(_("Indiquez la date d'effet du changement."))
        if self.date_effect > fields.Date.context_today(self):
            raise UserError(_("La date d'effet ne peut être postérieure à aujourd'hui."))
        closing = company.sudo()._get_last_closing_move()
        # The closing day is the UTC day of closing_datetime, not converted to the user's zone: Odoo
        # sets it to the end of the closing's day in UTC (stock_account/models/res_company.py:70) and
        # compares the stock moves with it in UTC (:91-99), as _l10n_ma_start does with date_effect.
        # odoo20: keep utc-day - the closing convention is the UTC day (stock_account res_company.py:70)
        closing_day = closing and closing.closing_datetime.date()
        if closing and self.date_effect <= closing_day:
            raise UserError(_(
                "La date d'effet doit suivre la dernière clôture de stock, du %(date)s : une période "
                "clôturée ne se rejoue pas.", date=format_date(self.env, closing_day)))
        # Odoo values an earlier date with the current method (stock_account product.py:145-176): the
        # inventory of the last closing is archived first, valued as that closing was. Only when it
        # can be archived, final: no family left at standard cost (this wizard is its way out) and
        # no gap with the ledger (stock_closing_wizard.py: a provisional inventory keeps nothing).
        if closing and not company.sudo()._l10n_ma_stock_inventory_attachment(closing) \
                and self._l10n_ma_closing_inventory_final(closing):
            raise UserError(_(
                "Imprimez d'abord l'inventaire détaillé de la clôture du %(date)s : il est archivé tel "
                "que cette clôture l'a valorisé, avant que la méthode change.",
                date=format_date(self.env, closing_day)))

    def _l10n_ma_company_alone(self):
        """The company as superuser, alone in the allowed companies: `with_company` keeps the
        other allowed ones, and Odoo's FIFO opening stack reads the moves of every allowed company
        (stock_account product.py:680-693) while the replay takes this company's only (:267-275)."""
        company = self.company_id
        return company.sudo().with_company(company).with_context(allowed_company_ids=company.ids)

    def _l10n_ma_closing_inventory_final(self, closing):
        """Whether the detailed inventory of `closing` could be archived as final now."""
        company = self._l10n_ma_company_alone()
        if company._l10n_ma_stock_standard_family_left():
            return False
        inventory = self.env["l10n_ma.stock.closing.wizard"].new({"company_id": company.id, "date": closing.date})
        closing_move = company._l10n_ma_stock_closing_move(closing.date)
        return inventory._l10n_ma_inventory_values(company, closing_move)["final"]

    def _l10n_ma_check_shared_product(self):
        """The category of a product shared by all companies is one for all: moving it changes its
        method in every company whose family method differs. The wizard computes and replays the
        chosen company only, so a move done in another `ma` company where the method would change
        too is refused."""
        template = self.product_tmpl_id
        if template.company_id:
            return
        for company in template._l10n_ma_stock_moved_companies():
            if company == self.company_id:
                continue
            company = company.sudo()
            new = self.new_categ_id.with_company(company).sudo().property_cost_method or company.cost_method
            if template.sudo().with_company(company).cost_method != new:
                raise UserError(_(
                    "L'article %(product)s est partagé et mouvementé dans la société %(company)s, où sa "
                    "méthode de coût changerait aussi. Passez par la catégorie, société par société.",
                    product=template.display_name, company=company.name,
                ))

    def _l10n_ma_apply_change(self):
        """Writes the change and replays the valuation of its products from the effective date
        (stock_account product.py:247-265); the lock lets this call through."""
        # sudo: the accounting manager's validated decision; the method is not theirs to write
        # through the product or company forms, which this wizard replaces (D6). The company alone:
        # the replay never reads another company's moves (_l10n_ma_company_alone).
        # active_test: archived goods are replayed too, as the impact counts them (_l10n_ma_products).
        company = self._l10n_ma_company_alone()
        start = self._l10n_ma_start()
        with cursor_marker(self.env, METHOD_CHANGE_KEY, start):
            if self.scope == "category":
                self.categ_id.with_env(company.env).with_context(active_test=False).write(
                    {"property_cost_method": self.cost_method})
                return
            if self.scope == "company":
                company.write({"cost_method": self.cost_method})
                # Odoo replays only the families it reads as having no method, which the ir.default
                # fallback hides (stock_account res_company.py:18-30), and refreshes no cost
                products = company._l10n_ma_stock_company_method_products()
            else:
                template = self.product_tmpl_id.with_env(company.env).with_context(active_test=False)
                template.write({"categ_id": self.new_categ_id.id})
                products = template.product_variant_ids
            products._correct_inventory_valuation(start)
            products._update_standard_price()
            # the cost of each lot of a product valued by lot, after the replay, as Odoo does on a
            # category change (stock_account product.py:767-770): the next issue reads it
            lot_valuated = products.filtered("lot_valuated")
            if lot_valuated:
                company.env["stock.lot"].search([("product_id", "in", lot_valuated.ids)])._update_standard_price()

    def _l10n_ma_set_revaluation_date(self):
        """Keeps on the company the effective date of its last change, the latest one: Odoo would
        replay a value corrected before it with the current method (models/stock_move.py)."""
        # sudo: the accounting manager's validated change; the field is not theirs to write.
        company = self.company_id.sudo()
        if not company.l10n_ma_stock_revaluation_date or company.l10n_ma_stock_revaluation_date < self.date_effect:
            with cursor_marker(self.env, REVALUATION_DATE_KEY, True):
                company.l10n_ma_stock_revaluation_date = self.date_effect

    def _l10n_ma_measure(self, products):
        context = {"allowed_company_ids": self.company_id.ids}
        values = products.with_company(self.company_id).with_context(**context)
        outs = self.env["stock.move"].sudo().search([
            ("company_id", "=", self.company_id.id), ("product_id", "in", products.ids),
            ("state", "=", "done"), ("is_out", "=", True), ("date", ">=", self._l10n_ma_start()),
        ])
        return sum(values.mapped("total_value")), {move.id: move.value for move in outs}

    def _l10n_ma_simulate(self):
        """(value before, value after, outgoing moves revalued) of the change, computed by applying
        it in a savepoint rolled back."""
        products = self._l10n_ma_products()
        before, out_before = self._l10n_ma_measure(products)
        savepoint = self.env.cr.savepoint()
        try:
            self._l10n_ma_apply_change()
            self.env.flush_all()
            self.env.invalidate_all()
            after, out_after = self._l10n_ma_measure(products)
        finally:
            savepoint.close(rollback=True)
            self.env.invalidate_all()
        currency = self.company_id.currency_id
        revalued = sum(1 for move_id, value in out_after.items()
                       if currency.compare_amounts(value, out_before.get(move_id, 0.0)))
        return currency.round(before), currency.round(after), revalued

    def _l10n_ma_reopen(self):
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_compute_impact(self):
        self._l10n_ma_check()
        before, after, revalued = self._l10n_ma_simulate()
        self.write({
            "value_before": before,
            "value_after": after,
            "value_gap": after - before,
            "revalued_count": revalued,
            "impact_key": self._l10n_ma_key(),
        })
        return self._l10n_ma_reopen()

    def action_apply(self):
        self._l10n_ma_check()
        if not self.impact_ready:
            raise UserError(_("Calculez d'abord l'incidence du changement, puis validez-la."))
        if not (self.justification or "").strip():
            raise UserError(_("La justification du changement (ETIC, tableau A3) est obligatoire."))
        before, after, revalued = self._l10n_ma_simulate()
        currency = self.company_id.currency_id
        if (currency.compare_amounts(before, self.value_before) or currency.compare_amounts(after, self.value_after)
                or revalued != self.revalued_count):
            raise UserError(_("Le stock a changé depuis le calcul de l'incidence : calculez-la de nouveau."))
        # the posted gap is the one validated, whatever was written on the wizard since
        self.value_gap = after - before
        current, new = self._l10n_ma_methods()
        self._l10n_ma_apply_change()
        self._l10n_ma_set_revaluation_date()
        self._l10n_ma_post(current, new)
        return {"type": "ir.actions.act_window_close"}

    def _l10n_ma_post(self, current, new):
        labels = dict(self.env["product.category"]._fields["property_cost_method"]._description_selection(self.env))
        currency = self.company_id.currency_id

        def amount(value):
            return formatLang(self.env, value, currency_obj=currency)

        items = [
            (_("Nature"), _("méthode de coût %(old)s remplacée par %(new)s (%(scope)s)",
                            old=labels.get(current, current), new=labels.get(new, new),
                            scope=dict(SCOPES)[self.scope])),
            (_("Date d'effet"), format_date(self.env, self.date_effect)),
            (_("Valeur avant"), amount(self.value_before)),
            (_("Valeur après"), amount(self.value_after)),
            (_("Écart"), amount(self.value_gap)),
            (_("Point de reprise annulé"), _(
                "valorisation annulée et rejouée depuis le %(date)s, %(count)s sortie(s) revalorisée(s)",
                date=format_date(self.env, self.date_effect),
                count=self.revalued_count,
            )),
            (_("Justification (ETIC A3)"), self.justification),
        ]
        body = Markup("<p>%s</p><ul>%s</ul>") % (
            _("Changement de méthode de coût validé"),
            Markup().join(Markup("<li><strong>%s</strong> : %s</li>") % item for item in items),
        )
        if self.scope == "category":
            target = self.categ_id
        elif self.scope == "product":
            target = self.product_tmpl_id
        else:
            target = self.company_id.partner_id
        # sudo: posted by the accounting manager on a record they may not write; the author stays
        # the user.
        target.sudo().message_post(body=body)
