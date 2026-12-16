# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class AccountAsset(models.Model):
    _inherit = "account.asset"

    # Optional: a leased or non-owned machine has none; several assets may share one (a
    # later capitalised overhaul).
    qs_lot_id = fields.Many2one(
        "stock.lot",
        "Serial Number",
        domain="[('product_id.tracking', '=', 'serial')]",
        check_company=True,
        index=True,
        copy=False,
        help="The serial number of the machine this asset capitalises.",
    )
    qs_lot_sold = fields.Boolean(
        "Serial Number Sold",
        compute="_compute_qs_lot_sold",
        search="_search_qs_lot_sold",
        help="The last done move of the serial number ends at a customer location: the asset "
        "is to be disposed of with the Remove wizard.",
    )

    @api.depends("qs_lot_id")
    def _compute_qs_lot_sold(self):
        sold = self._qs_sold_lot_ids(self.qs_lot_id)
        for asset in self:
            asset.qs_lot_sold = asset.qs_lot_id.id in sold

    def _search_qs_lot_sold(self, operator, value):
        # The ORM gives ('in', [True]) and negates it for the other conditions.
        if operator != "in":
            return NotImplemented
        # The assets with a serial number, with the user's rights: record rules and
        # companies apply to the asset.
        linked = self.with_context(active_test=False).search([("qs_lot_id", "!=", False)])
        return [("qs_lot_id", "in", list(self._qs_sold_lot_ids(linked.qs_lot_id)))]

    @api.constrains("qs_lot_id")
    def _check_qs_lot_id(self):
        # sudo: the user linking may not read lots (an accountant without stock rights).
        for asset in self.sudo().filtered("qs_lot_id"):
            if asset.qs_lot_id.product_id.tracking != "serial":
                raise ValidationError(
                    self.env._(
                        "%(lot)s is not the serial number of a product tracked by serial "
                        "number: asset %(asset)s cannot be linked to it.",
                        lot=asset.qs_lot_id.display_name,
                        asset=asset.display_name,
                    )
                )

    @api.model_create_multi
    def create(self, vals_list):
        assets = super().create(vals_list)
        if assets.qs_lot_id:
            self._qs_invalidate_lot_assets()
        return assets

    def write(self, vals):
        res = super().write(vals)
        if {"qs_lot_id", "active", "company_id"} & set(vals):
            self._qs_invalidate_lot_assets()
        return res

    def unlink(self):
        linked = bool(self.qs_lot_id)
        res = super().unlink()
        if linked:
            self._qs_invalidate_lot_assets()
        return res

    def _qs_invalidate_lot_assets(self):
        # stock.lot.qs_asset_ids is a search, not an inverse: no dependency reaches it.
        self.env["stock.lot"].invalidate_model(["qs_asset_ids"])

    @api.model
    def _qs_sold_lot_ids(self, lots):
        """The ids of `lots` whose last done move line with a positive quantity, by date then
        id, ends at a location of a sold usage."""
        if not lots:
            return set()
        # sudo: an accountant reads no move line; only lot ids leave this method.
        lines = (
            self.env["stock.move.line"]
            .sudo()
            .search_fetch(
                [("lot_id", "in", lots._origin.ids), ("state", "=", "done")],
                ["lot_id", "location_dest_id", "quantity", "uom_id"],
                order="date desc, id desc",
            )
        )
        last = {}
        for line in lines:
            # A line corrected to nothing moved nothing (rounding of its unit).
            if line.lot_id.id not in last and line.uom_id.compare(line.quantity, 0) > 0:
                last[line.lot_id.id] = line
        usages = self._qs_sold_location_usages()
        return {lot_id for lot_id, line in last.items() if line.location_dest_id.usage in usages}

    @api.model
    def _qs_sold_location_usages(self):
        return ("customer",)
