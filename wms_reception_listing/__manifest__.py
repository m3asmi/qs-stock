{
    "name": "Reception Listing",
    "summary": "Import du Listing client et rapport d'import",
    "version": "19.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": [
        "stock",
        "wms_pallet",
        "report_xlsx",
    ],
    "data": [
        "security/ir.model.access.csv",
        "security/wms_reception_listing_security.xml",
        "data/wms_reception_listing_sequence.xml",
        "views/wms_reception_listing_views.xml",
        "views/wms_reception_listing_wizard_views.xml",
    ],
    "installable": True,
}
