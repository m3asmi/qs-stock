# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
from odoo import models

MANAGER_GROUP = "wms_security.group_responsable_logistique"

# The accounting side of the report, the only part that needs sudo. The journal
# items themselves (stock_fifo_real_time_aml_ids) stay out: the manager cannot
# read them, and writing them onto the user's records raises an AccessError.
ACCOUNT_FIELDS = ("account_value", "account_qty_at_date")
# What the OCA compute reads on the sudo records for the stock side.
STOCK_FIELDS = ("qty_available", "total_value", "stock_move_ids")


class ProductProduct(models.Model):
    _inherit = "product.product"

    def _compute_inventory_value(self):
        if self.env.su or not self.env.user.has_group(MANAGER_GROUP):
            return super()._compute_inventory_value()
        # The OCA report requires read access on journal items before it sums
        # them in SQL (stock_account_valuation_report, product_product.py:58).
        # The logistics manager gets the aggregated figures only, never the
        # journal items themselves: compute under sudo, read-only, then copy
        # the accounting results onto the user's records. Sudo does not check
        # the companies of the context, so they are read here as the user first.
        privileged = self.sudo().with_context(
            allowed_company_ids=self.env.companies.ids
        )
        super(ProductProduct, privileged)._compute_inventory_value()
        accounting = {
            source.id: (
                {fname: source[fname] for fname in ACCOUNT_FIELDS},
                source.valuation_move_ids.ids,
            )
            for source in privileged
        }
        # The stock side (quantities, values, valued moves) is read as the user,
        # so a location or warehouse in the context stays under the user's rules.
        # The cache does not tell sudo values apart: drop what the sudo compute read.
        self.invalidate_recordset(STOCK_FIELDS)
        to_date = self.env.context.get("at_date", False)
        valued = self.with_context(to_date=to_date) if to_date else self
        for product, own in zip(self, valued, strict=True):
            values, move_ids = accounting[product.id]
            for fname, value in values.items():
                product[fname] = value
            # Even an empty Many2many write checks read on journal items
            # (orm/fields_relational.py:1588-1594): set it through sudo.
            product.sudo().stock_fifo_real_time_aml_ids = self.env["account.move.line"]
            product.valuation_move_ids = (
                self.env["stock.move"].browse(move_ids)._filtered_access("read")
            )
            product.stock_value = own.total_value
            product.qty_at_date = own.qty_available
            if product.valuation == "real_time":
                product.valuation_discrepancy = (
                    product.stock_value - product.account_value
                )
                product.qty_discrepancy = (
                    product.qty_at_date - product.account_qty_at_date
                )
            else:
                product.valuation_discrepancy = 0.0
                product.qty_discrepancy = 0.0
        return None
