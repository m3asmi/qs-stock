# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class StockPickingType(models.Model):
    _inherit = "stock.picking.type"

    qs_variance_reason_required = fields.Boolean(
        string="Reason Required",
        help="Transfers of this type are validated only with a reason from the stock "
        "variance reasons of their company: entries and exits without an origin "
        "document.",
    )
