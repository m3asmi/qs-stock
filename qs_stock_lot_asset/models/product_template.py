# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    @api.constrains("tracking")
    def _check_qs_asset_lot_tracking(self):
        # sudo: the assets linked to a serial number of these products, whoever edits them.
        assets = (
            self.env["account.asset"]
            .sudo()
            .with_context(active_test=False)
            .search([("qs_lot_id.product_id.product_tmpl_id", "in", self.ids)])
        )
        assets._check_qs_lot_id()
