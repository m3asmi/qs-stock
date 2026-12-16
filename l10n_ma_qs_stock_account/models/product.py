from collections import defaultdict

from odoo import api, models

from .res_company import METHOD_CHANGE_KEY


class ProductCategory(models.Model):
    _inherit = "product.category"

    def write(self, vals):
        company = self.env.company
        if "property_cost_method" not in vals or company.chart_template != "ma":
            return super().write(vals)
        # property_cost_method is company dependent: the write sets it for the current company.
        # Archived goods count: reactivated, they would carry the method changed meanwhile.
        changed = self.filtered(lambda c: c.property_cost_method != vals["property_cost_method"])
        if changed and not self.env.cr.cache.get(METHOD_CHANGE_KEY):
            new_method = vals["property_cost_method"] or company.cost_method
            products = self.env["product.product"].with_company(company).with_context(active_test=False).search(
                [*company._l10n_ma_stock_lock_domain(), ("categ_id", "in", changed.ids)])
            company._l10n_ma_stock_check_unlocked(products.filtered(lambda p: p.cost_method != new_method))
        res = super().write(vals)
        company._l10n_ma_stock_check_standard(
            self.env["product.template"].with_company(company).with_context(active_test=False).search(
                [*company._l10n_ma_stock_goods_domain(), ("categ_id", "in", self.ids)]))
        return res


class ProductTemplate(models.Model):
    _inherit = "product.template"

    @api.model_create_multi
    def create(self, vals_list):
        templates = super().create(vals_list)
        templates._l10n_ma_stock_check_standard()
        return templates

    def write(self, vals):
        if "categ_id" in vals and not self.env.cr.cache.get(METHOD_CHANGE_KEY):
            self._l10n_ma_stock_check_category_lock(self.env["product.category"].browse(vals["categ_id"]))
        res = super().write(vals)
        if "categ_id" in vals or "is_storable" in vals or "company_id" in vals:
            self._l10n_ma_stock_check_standard()
        return res

    def _l10n_ma_stock_moved_companies(self):
        """{company: products} of the `ma` companies where these products have a done valued move."""
        # sudo: the moves of every company tell where the product's method applies, whoever writes.
        groups = self.env["stock.move"].sudo()._read_group([
            ("product_id.product_tmpl_id", "in", self.ids),
            ("company_id.chart_template", "=", "ma"),
            ("state", "=", "done"),
            "|", ("is_in", "=", True), ("is_out", "=", True),
        ], ["company_id", "product_id"])
        result = defaultdict(lambda: self.browse())
        for company, product in groups:
            result[company] |= self.browse(product.product_tmpl_id.id)
        return result

    def _l10n_ma_stock_by_company(self):
        """The products grouped by the companies whose rules apply: their own; for a product shared
        by all companies, the current one and every `ma` company where it has a done valued move, its
        cost method being company dependent (account/models/product.py:207-217)."""
        result = defaultdict(lambda: self.browse())
        shared = self.filtered(lambda template: not template.company_id)
        for company, templates in (self - shared).grouped("company_id").items():
            result[company] |= templates
        if shared:
            result[self.env.company] |= shared
            for company, templates in shared._l10n_ma_stock_moved_companies().items():
                result[company] |= templates
        return result

    def _l10n_ma_stock_check_standard(self):
        for company, templates in self._l10n_ma_stock_by_company().items():
            company.sudo()._l10n_ma_stock_check_standard(templates)

    def _l10n_ma_stock_check_category_lock(self, category):
        """Moving a moved product to a family of another cost method changes its method too
        (decision D6): refused outside the cost method wizard, in each company concerned, the
        product stored or not: made storable again, it keeps its moves."""
        for company, templates in self._l10n_ma_stock_by_company().items():
            company = company.sudo()
            if company.chart_template != "ma":
                continue
            new_method = category.with_company(company).sudo().property_cost_method or company.cost_method
            # sudo: a guard reading the product in a company the user may not work in.
            moved = templates.sudo().with_company(company).filtered(lambda t: t.cost_method != new_method)
            company._l10n_ma_stock_check_unlocked(moved.with_context(active_test=False).product_variant_ids)
