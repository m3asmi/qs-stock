# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Stock Snapshot",
    "version": "20.0.2.4.0",
    "author": "Qamar Soft",
    "summary": (
        "Stock-at-a-date snapshots (monthly/daily with retention) + DLC/expiry email alerts "
        "and forfait threshold alerts for third-party-logistics owner stock billing."
    ),
    "category": "Inventory",
    # wms_pallet : l'alerte DLC lit la DLC des lignes de lot des palettes en
    # stock, et lance le contrôle de traçabilité manquante de ce module.
    "depends": ["stock", "mail", "product_expiry", "wms_pallet"],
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
    "license": "AGPL-3",
}
