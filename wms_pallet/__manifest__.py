{
    "name": "Pallet",
    "summary": "Référentiel Palette : unité logistique de premier rang du WMS 3PL",
    "version": "20.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": [
        "stock",
        "wms_zone_constraint",
        "barcodes_generator_abstract",
    ],
    "data": [
        "data/wms_pallet_sequence.xml",
        "data/wms_pallet_dimension_data.xml",
        "data/wms_pallet_open_actions.xml",
        "data/wms_traceability_alert.xml",
        "views/wms_pallet_views.xml",
        "views/wms_pallet_dimension_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
