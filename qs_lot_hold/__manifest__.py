# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "QS Lot Hold",
    "summary": "Hold state of a lot (available, pending, blocked), traced decisions, "
    "no reservation nor ordinary move of a held lot, dedicated operation.",
    "version": "20.0.1.3.0",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": ["stock", "product_expiry"],
    "data": [
        "security/qs_lot_hold_groups.xml",
        "security/ir.access.csv",
        "data/ir_cron.xml",
        "wizard/qs_stock_lot_hold_decide_views.xml",
        "wizard/qs_stock_lot_hold_operation_views.xml",
        "views/stock_lot_views.xml",
        "views/product_template_views.xml",
        "views/stock_picking_type_views.xml",
    ],
}
