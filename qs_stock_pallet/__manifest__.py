# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "QS Stock Pallet",
    "summary": "Pallets named by SSCC, palletisation of a transfer by capacity, "
    "neutral GS1-128 pallet label and packing list per pallet.",
    "version": "20.0.1.0.2",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": ["stock"],
    "data": [
        "security/ir.access.csv",
        "report/qs_stock_pallet_reports.xml",
        "report/report_pallet_label.xml",
        "report/report_pallet_packing_list.xml",
        "wizard/qs_stock_palletize_views.xml",
        "wizard/qs_stock_sscc_settings_views.xml",
        "views/stock_package_type_views.xml",
        "views/stock_package_views.xml",
        "views/stock_picking_views.xml",
    ],
}
