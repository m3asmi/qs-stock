# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "QS Lot Recall",
    "summary": "Traceability dossier of a lot assembled on the server (materials, "
    "suppliers, produced lots, customers net of returns), lots of a transfer, "
    "exposed lots of a location put on hold at once, lots with done moves kept.",
    "version": "20.0.1.0.0",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": ["qs_lot_hold"],
    "data": [
        "security/ir.access.csv",
        "report/qs_lot_recall_dossier_report.xml",
        "views/qs_lot_recall_dossier_views.xml",
        "wizard/qs_lot_recall_exposure_views.xml",
        "views/stock_lot_views.xml",
        "views/stock_picking_views.xml",
        "views/qs_lot_recall_menus.xml",
    ],
}
