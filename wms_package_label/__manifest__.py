# Copyright (C) 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
{
    "name": "Package Label",
    "summary": "SSCC / pallet barcode generation and label report for stock.package",
    "version": "19.0.2.0.0",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "category": "Warehouse",
    "depends": [
        "barcodes_generator_abstract",
        "stock",
    ],
    "data": [
        "security/ir.model.access.csv",
        "data/barcode_rule.xml",
        "data/wms_label_template.xml",
        "report/package_label_report.xml",
        "views/wms_label_template_views.xml",
        "views/stock_package_views.xml",
        "views/stock_location_views.xml",
        "wizard/wms_package_label_print_wizard_views.xml",
    ],
    "installable": True,
    "application": False,
}
