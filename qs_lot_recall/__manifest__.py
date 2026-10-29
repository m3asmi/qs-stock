# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "QS Lot Recall",
    "summary": "Traceability dossier of a lot assembled on the server (materials, "
    "suppliers, produced lots, customers net of returns), lots of a transfer, "
    "exposed lots of a location put on hold at once, lots with done moves and done "
    "moves kept from deletion, alert on a risk and its notification with proof and "
    "deputies, recall with returns, destructions, unrecovered quantities, costs and "
    "closing.",
    "version": "20.0.1.5.0",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": ["qs_lot_hold"],
    "data": [
        "security/qs_lot_recall_groups.xml",
        "security/ir.access.csv",
        "data/qs_lot_recall_alert_data.xml",
        "data/qs_lot_recall_data.xml",
        "report/qs_lot_recall_dossier_report.xml",
        "report/qs_lot_recall_notification_report.xml",
        "views/qs_lot_recall_dossier_views.xml",
        "views/qs_lot_recall_alert_views.xml",
        "views/qs_lot_recall_notification_views.xml",
        "views/qs_lot_recall_views.xml",
        "wizard/qs_lot_recall_exposure_views.xml",
        "wizard/qs_lot_recall_destroy_views.xml",
        "views/stock_lot_views.xml",
        "views/stock_picking_views.xml",
        "views/res_config_settings_views.xml",
        "views/qs_lot_recall_menus.xml",
    ],
}
