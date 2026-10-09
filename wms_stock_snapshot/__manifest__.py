# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
{
    "name": "Stock Snapshot",
    "version": "20.0.2.1.0",
    "author": "Qamar Soft",
    "summary": "Stock-at-a-date snapshots (monthly/daily with retention) + DLC/expiry email alerts and forfait threshold alerts for third-party-logistics owner stock billing.",
    "category": "Inventory",
    "depends": ["stock", "mail", "product_expiry"],
    "data": [
        "data/ir_cron.xml",
        "data/mail_templates.xml",
        "views/wms_stock_snapshot_views.xml",
        "views/wms_snapshot_wizard_views.xml",
        "views/res_config_settings_views.xml",
        "views/menu.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
    "license": "LGPL-3",
}
