# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "QS Stock Barcodes GS1",
    "summary": "Read GS1-128 labels in the barcode screens of stock_barcodes: product, lot, "
    "expiry date and quantity from one scan.",
    "version": "20.0.1.0.0",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": ["stock_barcodes", "barcodes_gs1_nomenclature", "product_expiry"],
    "data": [
        "views/res_config_settings_views.xml",
        "views/stock_barcodes_read_views.xml",
    ],
}
