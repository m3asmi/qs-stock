{
    "name": "Reception Listing",
    "summary": "Import du Listing client et rapport d'import",
    "version": "20.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": [
        "stock",
        "wms_pallet",
        "report_xlsx",
    ],
    "data": [
        "data/wms_reception_listing_sequence.xml",
        "views/wms_reception_listing_views.xml",
        "views/wms_reception_listing_wizard_views.xml",
        "views/wms_reception_listing_line_add_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
