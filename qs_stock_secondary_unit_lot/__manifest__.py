# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "QS Stock per Lot and Location in Secondary Units",
    "summary": "Secondary quantity of a move summed from its lines, and the stock of "
    "each lot per location in its secondary unit, counted from the done move lines.",
    "version": "20.0.1.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "AGPL-3",
    "application": False,
    "installable": True,
    "depends": ["stock_secondary_unit"],
    "data": [
        "security/ir.access.csv",
        "views/stock_picking_views.xml",
        "views/qs_stock_secondary_quantity_views.xml",
    ],
}
