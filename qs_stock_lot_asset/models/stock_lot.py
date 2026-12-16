# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, fields, models


class StockLot(models.Model):
    _inherit = "stock.lot"

    # Only for the users who may read assets: a stock user without accounting rights
    # neither reads nor loads it. Computed with the user's rights, not as the inverse of
    # qs_lot_id (a One2many reads its inverse as superuser): record rules and allowed
    # companies apply to the assets of a shared lot.
    qs_asset_ids = fields.Many2many(
        "account.asset",
        string="Assets",
        compute="_compute_qs_asset_ids",
        # Read keeps archived assets (an x2many drops inactive records otherwise).
        context={"active_test": False},
        groups="account.group_account_invoice,account.group_account_readonly",
        help="The fixed assets capitalising the machine of this serial number.",
    )

    # The value depends on who reads it: cached per user and allowed companies. The assets
    # drop it from the cache when they are linked or unlinked (account.asset).
    @api.depends_context("uid", "allowed_company_ids")
    def _compute_qs_asset_ids(self):
        # Archived assets included; the user's rights and companies still apply.
        assets = (
            self.env["account.asset"]
            .with_context(active_test=False)
            .search([("qs_lot_id", "in", self._origin.ids)])
        )
        for lot in self:
            lot.qs_asset_ids = assets.filtered(lambda a, lot=lot: a.qs_lot_id == lot._origin)

    @api.constrains("product_id", "company_id")
    def _check_qs_asset_lot(self):
        # sudo: the linked assets whoever edits the lot (a stock user reads no asset).
        assets = (
            self.env["account.asset"]
            .sudo()
            .with_context(active_test=False)
            .search([("qs_lot_id", "in", self.ids)])
        )
        assets._check_qs_lot_id()
        assets._check_company(["qs_lot_id"])
