# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import fields, models, tools
from odoo.tools import SQL


class QsStockCommitmentAvailability(models.Model):
    _name = "qs.stock.commitment.availability"
    _description = "Stock Commitment Availability"
    _auto = False
    _order = "product_id, lot_id, location_id"

    _depends = {
        "qs.stock.commitment.line": ["company_id", "reservation_id", "state"],
        "stock.location": ["usage"],
        "stock.move": ["state"],
        "stock.move.line": [
            "lot_id",
            "location_id",
            "move_id",
            "product_id",
            "quantity_product_uom",
        ],
        "stock.quant": [
            "company_id",
            "location_id",
            "lot_id",
            "product_id",
            "quantity",
            "reserved_quantity",
        ],
        "stock.reservation": ["move_id"],
    }

    company_id = fields.Many2one("res.company", readonly=True)
    product_id = fields.Many2one("product.product", string="Product", readonly=True)
    lot_id = fields.Many2one("stock.lot", string="Lot", readonly=True)
    location_id = fields.Many2one("stock.location", string="Location", readonly=True)
    uom_id = fields.Many2one(related="product_id.uom_id", string="Unit")
    physical_qty = fields.Float(
        string="On Hand", digits="Product Unit", readonly=True
    )
    committed_qty = fields.Float(
        string="Committed",
        digits="Product Unit",
        readonly=True,
        help="Reserved by committed stock commitments.",
    )
    other_reserved_qty = fields.Float(
        string="Reserved Otherwise",
        digits="Product Unit",
        readonly=True,
        help="Reserved by other stock moves.",
    )
    held_qty = fields.Float(
        string="Held",
        digits="Product Unit",
        readonly=True,
        help="On hand that nothing may use, such as a lot on hold.",
    )
    available_qty = fields.Float(
        string="Available",
        digits="Product Unit",
        readonly=True,
        help="On hand minus everything reserved or held.",
    )

    def _held_qty_sql(self):
        """SQL expression of the held quantity of a row of ``quant`` (columns
        company_id, product_id, lot_id, location_id, physical_qty and
        reserved_qty): nothing here; a module that keeps stock from use returns
        its own, which the available quantity leaves out."""
        return SQL("0")

    def init(self):
        # SQL view: the quants aggregated per company, product, lot and
        # internal location, beside what the commitments' reservations hold.
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(
            SQL(
                """
                CREATE OR REPLACE VIEW %s AS (
                    WITH quant AS (
                        SELECT MIN(q.id) AS id,
                               q.company_id,
                               q.product_id,
                               q.lot_id,
                               q.location_id,
                               SUM(q.quantity) AS physical_qty,
                               SUM(q.reserved_quantity) AS reserved_qty
                          FROM stock_quant q
                          JOIN stock_location l ON l.id = q.location_id
                         WHERE l.usage = 'internal'
                      GROUP BY q.company_id, q.product_id, q.lot_id, q.location_id
                    ), held AS (
                        SELECT quant.*, %s AS held_qty
                          FROM quant
                    ), committed AS (
                        SELECT cl.company_id,
                               ml.product_id,
                               ml.lot_id,
                               ml.location_id,
                               SUM(ml.quantity_product_uom) AS committed_qty
                          FROM qs_stock_commitment_line cl
                          JOIN stock_reservation r ON r.id = cl.reservation_id
                          JOIN stock_move m ON m.id = r.move_id
                          JOIN stock_move_line ml ON ml.move_id = m.id
                         WHERE cl.state = 'committed'
                           AND m.state NOT IN ('done', 'cancel')
                      GROUP BY cl.company_id, ml.product_id, ml.lot_id, ml.location_id
                    )
                    SELECT held.id,
                           held.company_id,
                           held.product_id,
                           held.lot_id,
                           held.location_id,
                           held.physical_qty,
                           COALESCE(c.committed_qty, 0) AS committed_qty,
                           held.reserved_qty - COALESCE(c.committed_qty, 0)
                               AS other_reserved_qty,
                           held.held_qty,
                           held.physical_qty - held.reserved_qty - held.held_qty
                               AS available_qty
                      FROM held
                 LEFT JOIN committed c
                        -- A shared location (no company) shows no company's
                        -- commitments: they count as reserved otherwise.
                        ON c.company_id = held.company_id
                       AND c.product_id = held.product_id
                       AND c.location_id = held.location_id
                       AND c.lot_id IS NOT DISTINCT FROM held.lot_id
                )
                """,
                SQL.identifier(self._table),
                self._held_qty_sql(),
            )
        )
