# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class StockPickingType(models.Model):
    _inherit = "stock.picking.type"

    qs_hold_done_lots = fields.Boolean(
        string="Hold Lots on Done",
        help="Each available lot moved by a done operation of this type goes back "
        "to pending, until a release decision (a return to inspect, for instance).",
    )
