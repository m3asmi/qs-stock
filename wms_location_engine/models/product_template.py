# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models

_ABC_SELECTION = [
    ("a", "A — Fast-mover / High-priority"),
    ("b", "B — Medium-mover"),
    ("c", "C — Slow-mover / Low-priority"),
]


class ProductTemplate(models.Model):
    _inherit = "product.template"

    abc_classification = fields.Selection(
        selection=_ABC_SELECTION,
        string="ABC Classification",
        help=(
            "ABC rank for optimal-slot putaway suggestion: "
            "A = fast-movers placed at most-accessible slots, "
            "C = slow-movers placed at less-accessible slots."
        ),
        tracking=True,
    )
