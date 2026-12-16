# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class QsStockVarianceReason(models.Model):
    _name = "qs.stock.variance.reason"
    _description = "Stock Variance Reason"
    _order = "sequence, id"

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    justifies_shortage = fields.Boolean(
        help="A shortage recorded with this reason is backed by a document (for example a "
        "destruction report). Read by country modules, for instance for tax regularisations.",
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        index=True,
        default=lambda self: self.env.company,
    )
