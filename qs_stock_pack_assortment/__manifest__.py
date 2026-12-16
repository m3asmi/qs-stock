# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "QS Stock Pack Assortment",
    "summary": "Assortment cartons (prepacks): cartons formed on a transfer by assortment, "
    "one native package per carton, carton label and packing list per carton.",
    "version": "20.0.1.0.0",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": ["stock"],
    "data": [
        "security/ir.access.csv",
        "report/qs_stock_pack_assortment_reports.xml",
        "report/report_carton_label.xml",
        "report/report_carton_packing_list.xml",
        "wizard/qs_stock_assortment_pack_views.xml",
        "views/qs_stock_pack_assortment_views.xml",
        "views/stock_package_views.xml",
        "views/stock_picking_views.xml",
    ],
}
