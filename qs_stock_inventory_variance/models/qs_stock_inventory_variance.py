# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import AccessError


class QsStockInventoryVariance(models.Model):
    """A counted line of an inventory campaign, as it was when the campaign applied it.

    Copied from the applied quant (stock.quant._apply_inventory), whose company Odoo
    and the application checks already settled: no company check here that could
    block an application."""

    _name = "qs.stock.inventory.variance"
    _description = "Inventory Variance"
    _order = "inventory_id, location_id, product_id, id"
    _rec_name = "product_id"

    inventory_id = fields.Many2one(
        "stock.inventory",
        string="Campaign",
        required=True,
        readonly=True,
        index=True,
        ondelete="restrict",
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True, readonly=True, index=True
    )
    currency_id = fields.Many2one(related="company_id.currency_id")
    date = fields.Datetime(
        string="Applied On", required=True, readonly=True, default=fields.Datetime.now
    )
    applied_by_id = fields.Many2one(
        "res.users", string="Applied By", required=True, readonly=True
    )
    product_id = fields.Many2one(
        "product.product", string="Product", required=True, readonly=True, index=True
    )
    # Kept as it was at the application: the product may change category later.
    product_categ_id = fields.Many2one(
        "product.category", string="Product Category", readonly=True
    )
    uom_id = fields.Many2one(related="product_id.uom_id")
    lot_id = fields.Many2one("stock.lot", string="Lot/Serial Number", readonly=True)
    location_id = fields.Many2one(
        "stock.location", string="Location", required=True, readonly=True
    )
    theoretical_qty = fields.Float(
        string="Theoretical Quantity", digits="Product Unit", readonly=True
    )
    counted_qty = fields.Float(
        string="Counted Quantity", digits="Product Unit", readonly=True
    )
    variance_qty = fields.Float(string="Variance", digits="Product Unit", readonly=True)
    variance_percent = fields.Float(
        string="Variance (%)", digits=(16, 2), readonly=True, aggregator=None
    )
    first_count_qty = fields.Float(
        string="First Count", digits="Product Unit", readonly=True
    )
    counter_id = fields.Many2one("res.users", string="Counted By", readonly=True)
    recount_user_id = fields.Many2one("res.users", string="Recounted By", readonly=True)
    count_user_ids = fields.Many2many(
        "res.users",
        "qs_stock_inventory_variance_count_user_rel",
        "variance_id",
        "user_id",
        string="Counts Entered By",
        readonly=True,
    )
    recount_required = fields.Boolean(string="Beyond Threshold", readonly=True)
    # Restrict: a reason in use is archived, never deleted from the history.
    reason_id = fields.Many2one(
        "qs.stock.variance.reason", string="Reason", readonly=True, ondelete="restrict"
    )
    move_id = fields.Many2one("stock.move", string="Inventory Move", readonly=True)
    value = fields.Monetary(
        string="Variance Value",
        currency_field="currency_id",
        readonly=True,
        help="Value of the inventory move created by the application: negative for "
        "a loss. At average cost, the quantity times the average cost of the day.",
    )

    # A variance is a record of what the campaign applied: only the application
    # creates it, in sudo, and nobody but the superuser changes it.
    @api.model_create_multi
    def create(self, vals_list):
        self._check_written_by_application()
        return super().create(vals_list)

    def write(self, vals):
        self._check_written_by_application()
        return super().write(vals)

    def unlink(self):
        self._check_written_by_application()
        return super().unlink()

    @api.model
    def _check_written_by_application(self):
        if not self.env.su:
            raise AccessError(
                self.env._(
                    "An inventory variance is recorded when its campaign line is "
                    "applied: it is neither created, modified nor deleted by hand."
                )
            )

    def _line_name(self):
        self.ensure_one()
        return " - ".join(
            filter(
                None,
                [
                    self.product_id.display_name,
                    self.lot_id.name,
                    self.location_id.display_name,
                ],
            )
        )

    def _set_moves(self):
        """Keep the inventory move of each variance and its value, once the
        application has valued it (stock_account)."""
        moves = self.env["stock.move"].sudo().search(
            [("qs_inventory_variance_id", "in", self.ids)]
        )
        move_by_variance = {move.qs_inventory_variance_id: move for move in moves}
        for variance in self.sudo():
            move = move_by_variance.get(variance, moves.browse())
            variance.write({"move_id": move.id, "value": move.value})
