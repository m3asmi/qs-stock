import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import SQL

_logger = logging.getLogger(__name__)

# Marker set on the cursor, out of reach of a caller's context, while the cost method wizard applies
# the change it validated (wizard/stock_cost_method_wizard.py): the instant its replay starts from.
METHOD_CHANGE_KEY = "l10n_ma_qs_stock_account.method_change"
# Marker set on the cursor while the cost method wizard records the effective date of the change:
# the date that refuses earlier corrections is written there only.
REVALUATION_DATE_KEY = "l10n_ma_qs_stock_account.revaluation_date"

# (stock account, expense account, variation account) of the `ma` chart, by template id (D-10, D3,
# CGNC tome II, plan 611/612 and p. 225). 31211 already comes with the chart (template_ma.py:69-72).
STOCK_ACCOUNT_LINKS = [
    ("pcg_3111", "pcg_6111", "pcg_6114"),
    ("pcg_3112", "pcg_6112", "pcg_6114"),
    ("pcg_31212", "pcg_61212", "pcg_61241"),
    *((f"pcg_3122{n}", f"pcg_6122{n}", "pcg_61242") for n in range(1, 8)),
    *((f"pcg_3123{n}", f"pcg_6123{n}", "pcg_61243") for n in range(1, 4)),
]
LINK_FIELDS = ("account_stock_expense_id", "account_stock_variation_id")


class ResCompany(models.Model):
    _inherit = "res.company"

    l10n_ma_inventory_gain_account_id = fields.Many2one(
        "account.account",
        string="Compte des excédents d'inventaire",
        check_company=True,
        domain="[('account_type', 'in', ('income', 'income_other'))]",
        help="Inventaire permanent : un excédent constaté à l'inventaire est porté au crédit de ce "
        "compte (sous 758) au lieu du compte de l'emplacement d'inventaire. Vide : comportement "
        "d'Odoo.",
    )
    l10n_ma_stock_dormant_days = fields.Integer(
        string="Seuil de dormance (jours)",
        default=365,
        help="Un article sans entrée ni sortie du stock valorisé de la société pendant ce nombre de "
        "jours, jusqu'à la date de l'inventaire, est proposé comme candidat à dépréciation. Seuil "
        "de gestion, non légal ; 0 désactive ce seul critère.",
    )
    l10n_ma_stock_revaluation_date = fields.Date(
        string="Date d'effet du dernier changement de méthode de coût",
        readonly=True,
        help="Écrite par l'assistant « Changer la méthode de coût ». Odoo rejouerait la correction de "
        "valeur d'un mouvement antérieur avec la méthode actuelle : elle est refusée et passe par une "
        "écriture manuelle.",
    )

    @api.constrains("l10n_ma_stock_dormant_days")
    def _check_l10n_ma_stock_dormant_days(self):
        if any(company.l10n_ma_stock_dormant_days < 0 for company in self):
            raise ValidationError(_("Le seuil de dormance est un nombre de jours positif ou nul."))

    def write(self, vals):
        if "l10n_ma_stock_revaluation_date" in vals and not self.env.cr.cache.get(REVALUATION_DATE_KEY):
            raise UserError(_(
                "La date d'effet du dernier changement de méthode de coût est écrite par l'assistant "
                "« Changer la méthode de coût » seulement."
            ))
        method = vals.get("cost_method")
        if method and not self.env.cr.cache.get(METHOD_CHANGE_KEY):
            for company in self.filtered(lambda c: c.chart_template == "ma" and c.cost_method != method):
                company._l10n_ma_stock_check_unlocked(company._l10n_ma_stock_company_method_products(
                    company._l10n_ma_stock_lock_domain()))
        res = super().write(vals)
        if method == "standard":
            for company in self.filtered(lambda c: c.chart_template == "ma"):
                company._l10n_ma_stock_check_standard(
                    company._l10n_ma_stock_company_method_products().product_tmpl_id)
        return res

    def _get_last_closing_date(self):
        # The cost method wizard replays the valuation from the effective date it validated, which
        # follows the last closing, instead of from that closing (stock_account product.py:765,
        # res_company.py:28).
        return self.env.cr.cache.get(METHOD_CHANGE_KEY) or super()._get_last_closing_date()

    def _get_continental_realtime_variation_vals(self, at_date=None, extra_aml_vals_list=None):
        # Odoo moves, for each stock account with an expense account, the variation of the fiscal
        # year into that expense account (account/models/company.py:1529-1578): the continental
        # presentation of a perpetual valuation, whose bills debit the stock account. In periodic
        # valuation the bills already debit 611x/612x and the closing books the variation on
        # 6114/6124x (MA-7, invariant 5): a company of the `ma` chart valued in periodic only has
        # nothing to move. A mixed company keeps Odoo's behaviour (out of this task).
        if self.chart_template == "ma" and self._l10n_ma_stock_periodic_only():
            return []
        return super()._get_continental_realtime_variation_vals(at_date, extra_aml_vals_list)

    def _l10n_ma_stock_periodic_only(self):
        """Whether no good of the company, archived ones included, is valued in perpetual: its
        family's valuation in the company, else the company's default, as a product reads it
        (account/models/product.py:197-205). A family or a default in perpetual without goods
        leaves the company periodic only (invariant 5)."""
        self.ensure_one()
        families = self.env["product.template"].with_company(self).with_context(active_test=False).search(
            self._l10n_ma_stock_goods_domain()).categ_id
        return all((family.property_valuation or self.inventory_valuation) != "real_time"
                   for family in families.with_company(self))

    # Setup (post_init_hook and chart load)

    def _l10n_ma_stock_setup(self):
        """CGNC links of the stock accounts in empty fields, then average cost for a blank company
        (decision D5); an active company keeps its methods. Replayable."""
        for company in self.filtered(lambda c: c.chart_template == "ma"):
            company._l10n_ma_stock_link_accounts()
            if company._l10n_ma_stock_is_blank():
                company._l10n_ma_stock_set_average()

    def _l10n_ma_stock_link_accounts(self):
        """Fills the expense and variation accounts of each CGNC stock account where empty. A link
        that differs is kept and reported in the log. Returns the kept ones, as
        (stock account, field, account kept, CGNC account)."""
        self.ensure_one()
        # active_test: an archived company is only found among its own parents without it
        # (account/models/chart_template.py:1244-1248).
        chart = self.env["account.chart.template"].with_company(self).with_context(active_test=False)

        def ref(xmlid):
            return chart.ref(xmlid, raise_if_not_found=False)

        kept = []
        for stock_xmlid, *targets in STOCK_ACCOUNT_LINKS:
            account = ref(stock_xmlid)
            if not account:
                continue
            vals = {}
            for field, target in zip(LINK_FIELDS, map(ref, targets)):
                if not target:
                    continue
                if not account[field]:
                    vals[field] = target.id
                elif account[field] != target:
                    kept.append((account, field, account[field], target))
            if vals:
                account.write(vals)
        if kept:
            _logger.warning(
                "CGNC stock account links kept as they are for company %s: %s",
                self.id,
                "; ".join(
                    f"{account.code} {field} {current.code} (CGNC {target.code})"
                    for account, field, current, target in kept
                ),
            )
        return kept

    def _l10n_ma_stock_is_blank(self):
        """No move done and no stock balance (classe 31 of the CGNC, opening entries in draft
        included): the company has valued no stock yet."""
        self.ensure_one()
        # sudo: the setup runs for every company, whoever installs or loads the chart.
        if self.env["stock.move"].sudo().search_count(
                [("company_id", "=", self.id), ("state", "=", "done")], limit=1):
            return False
        return not self.env["account.move.line"].sudo().with_company(self).search_count([
            ("company_id", "=", self.id),
            ("parent_state", "!=", "cancel"),
            ("account_id.code", "=like", "31%"),
        ], limit=1)

    def _l10n_ma_stock_set_average(self):
        self.ensure_one()
        if self.cost_method == "standard":
            self.cost_method = "average"
        categories = self.env["product.category"].with_company(self).with_context(active_test=False).search([
            ("property_cost_method", "=", "standard"),
            ("company_id", "in", [False, self.id]),
        ])
        categories.write({"property_cost_method": "average"})

    # Rules on the cost method (invariants 3 and 4)

    def _l10n_ma_stock_goods_domain(self):
        return [("is_storable", "=", True), ("company_id", "in", [False, self.id])]

    def _l10n_ma_stock_lock_domain(self):
        """The products the lock looks at: those of the company, stored or not, a moved product
        made non-storable keeping its moves (the lock reads them)."""
        return [("company_id", "in", [False, self.id])]

    def _l10n_ma_stock_following_categories(self):
        """The families without a cost method of their own for the company. An unset company
        dependent value reads the company's method through ir.default (base/models/res_company.py:
        19-48, orm/fields.py:1378-1407), in a search too: only the raw column tells them apart."""
        self.ensure_one()
        self.env["product.category"].flush_model(["property_cost_method"])
        # SQL: the ORM always applies the fallback; the key of the company is absent or null.
        rows = self.env.execute_query(SQL(
            "SELECT id FROM product_category WHERE (property_cost_method->>%s) IS NULL", str(self.id)))
        return self.env["product.category"].browse([row[0] for row in rows])

    def _l10n_ma_stock_company_method_products(self, domain=None):
        """The company's goods (or the products of `domain`), archived ones included, valued at its
        own method: their family has none."""
        self.ensure_one()
        domain = self._l10n_ma_stock_goods_domain() if domain is None else domain
        return self.env["product.product"].with_company(self).with_context(active_test=False).search(
            [*domain, ("categ_id", "in", self._l10n_ma_stock_following_categories().ids)])

    def _l10n_ma_stock_check_unlocked(self, products):
        """Once a move of `products` is done in the company, their method changes only through the
        cost method wizard (decision D6, loi 9-88 art. 13)."""
        self.ensure_one()
        # sudo: a move of the company is enough, whoever may read it.
        if products and self.env["stock.move"].sudo().search_count([
            ("company_id", "=", self.id),
            ("product_id", "in", products.ids),
            ("state", "=", "done"),
            "|", ("is_in", "=", True), ("is_out", "=", True),
        ], limit=1):
            raise UserError(_(
                "La méthode de coût de ces articles est verrouillée : des mouvements de stock sont "
                "faits dans la société %(company)s. Changez-la par l'assistant « Changer la méthode "
                "de coût » (catégorie d'articles), qui chiffre l'incidence et la date.",
                company=self.name,
            ))

    def _l10n_ma_stock_standard_templates(self, templates):
        """Those of `templates` that are goods of the company valued at standard cost."""
        self.ensure_one()
        # sudo: a guard reading the products in a company the user may not work in.
        return templates.sudo().with_company(self).filtered(
            lambda t: t.is_storable and t.company_id.id in (False, self.id) and t.cost_method == "standard")

    def _l10n_ma_stock_check_standard(self, templates):
        """Refuses the standard cost on a family of valued goods (CGNC tome I p. 217: standards
        serve management, the statements need the actual cost)."""
        for company in self.filtered(lambda c: c.chart_template == "ma"):
            standard = company._l10n_ma_stock_standard_templates(templates)
            if standard:
                raise UserError(_(
                    "Le coût standard est refusé pour une famille de biens valorisés en stock de la "
                    "société %(company)s : %(families)s. Choisissez le coût moyen pondéré ou le FIFO.",
                    company=company.name,
                    families=", ".join(standard.categ_id.mapped("display_name")) or company.name,
                ))

    def _l10n_ma_stock_check_no_standard_family(self):
        """The detailed inventory is refused while a family of the company's goods stays at standard
        cost (an active company keeps its methods at install: decision D5)."""
        self.ensure_one()
        self._l10n_ma_stock_check_standard(self._l10n_ma_stock_goods())

    def _l10n_ma_stock_goods(self):
        """The company's goods, archived ones included."""
        self.ensure_one()
        return self.env["product.template"].with_company(self).with_context(active_test=False).search(
            self._l10n_ma_stock_goods_domain())

    def _l10n_ma_stock_standard_family_left(self):
        """Whether a family of the company's goods stays at standard cost, so that its detailed
        inventory cannot be printed."""
        self.ensure_one()
        return bool(self._l10n_ma_stock_standard_templates(self._l10n_ma_stock_goods()))
