# Copyright (C) 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Package Label",
    "summary": "Pallet label report for stock.package, on the pallets of qs_stock_pallet",
    "version": "20.0.3.0.0",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "category": "Warehouse",
    "depends": [
        "mail",
        "qs_stock_pallet",
        "stock",
        "web",
    ],
    "data": [
        "data/wms_label_print_subtype.xml",
        "data/wms_label_template.xml",
        "report/package_label_report.xml",
        "views/wms_label_template_views.xml",
        "views/stock_location_views.xml",
        "wizard/wms_package_label_print_wizard_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
    "application": False,
}
