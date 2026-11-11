# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "QS Stock Inventory Variance",
    "summary": "Variance lines kept per inventory campaign with their value, recount "
    "beyond a threshold, application by a validator who did not count, variance "
    "reasons, variance report, reason required on entries and exits without origin.",
    "version": "20.0.1.0.2",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": ["stock_account", "stock_inventory"],
    "data": [
        "security/qs_stock_inventory_variance_groups.xml",
        "security/ir.access.csv",
        "report/qs_inventory_variance_report.xml",
        "views/qs_stock_variance_reason_views.xml",
        "views/qs_stock_inventory_variance_views.xml",
        "views/stock_inventory_views.xml",
        "views/stock_quant_views.xml",
        "views/stock_picking_views.xml",
        "views/res_config_settings_views.xml",
    ],
}
