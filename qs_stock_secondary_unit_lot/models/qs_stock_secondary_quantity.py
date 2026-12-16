# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models, tools
from odoo.tools import SQL


class QsStockSecondaryQuantity(models.Model):
    _name = "qs.stock.secondary.quantity"
    _description = "Stock in Secondary Units"
    _auto = False
    _order = "product_id, lot_id, location_id, secondary_uom_id"

    _depends = {
        "stock.location": ["company_id", "usage"],
        "stock.move.line": [
            "location_dest_id",
            "location_id",
            "lot_id",
            "product_id",
            "secondary_uom_id",
            "secondary_uom_qty",
            "state",
        ],
    }

    company_id = fields.Many2one("res.company", string="Company", readonly=True)
    product_id = fields.Many2one("product.product", string="Product", readonly=True)
    lot_id = fields.Many2one("stock.lot", string="Lot", readonly=True)
    location_id = fields.Many2one("stock.location", string="Location", readonly=True)
    secondary_uom_id = fields.Many2one(
        "product.secondary.unit", string="Second Unit", readonly=True
    )
    # No aggregator: two rows may hold two units, so no group adds them up.
    quantity = fields.Float(
        string="On Hand",
        digits="Product Unit",
        readonly=True,
        aggregator=None,
        help="Secondary quantity of the done move lines entering the location, "
        "minus those leaving it, in the second unit of the row.",
    )

    def init(self):
        # Each done line with a secondary quantity enters its destination and
        # leaves its source. A row's id is the smallest of 2 x line id (entry)
        # and 2 x line id + 1 (exit): each (line, direction) is in one row
        # only, so the ids are unique and stay while the row's lines stand.
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(
            SQL(
                """
                CREATE OR REPLACE VIEW %s AS (
                    WITH done_line AS (
                        SELECT ml.id,
                               ml.product_id,
                               ml.lot_id,
                               ml.location_id,
                               ml.location_dest_id,
                               ml.secondary_uom_id,
                               ml.secondary_uom_qty
                          FROM stock_move_line ml
                         WHERE ml.state = 'done'
                           AND ml.secondary_uom_id IS NOT NULL
                           AND ml.secondary_uom_qty <> 0
                    ), flow AS (
                        SELECT id * 2 AS row_key,
                               product_id,
                               lot_id,
                               location_dest_id AS location_id,
                               secondary_uom_id,
                               secondary_uom_qty AS quantity
                          FROM done_line
                         UNION ALL
                        SELECT id * 2 + 1,
                               product_id,
                               lot_id,
                               location_id,
                               secondary_uom_id,
                               -secondary_uom_qty
                          FROM done_line
                    )
                    SELECT MIN(flow.row_key) AS id,
                           loc.company_id,
                           flow.product_id,
                           flow.lot_id,
                           flow.location_id,
                           flow.secondary_uom_id,
                           SUM(flow.quantity) AS quantity
                      FROM flow
                      JOIN stock_location loc ON loc.id = flow.location_id
                     WHERE loc.usage IN ('internal', 'transit')
                  GROUP BY loc.company_id,
                           flow.product_id,
                           flow.lot_id,
                           flow.location_id,
                           flow.secondary_uom_id
                    HAVING SUM(flow.quantity) <> 0
                )
                """,
                SQL.identifier(self._table),
            )
        )
