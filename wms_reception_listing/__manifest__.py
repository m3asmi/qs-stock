{
    "name": "Reception Listing",
    "summary": "Import du Listing client et rapport d'import",
    "version": "20.0.2.7.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "depends": [
        "stock",
        "wms_pallet",
        "report_xlsx",
        # Les étiquettes des palettes s'impriment depuis le listing, à la
        # demande (décision du 17 novembre 2026) : la réception dépend de
        # l'étiquette, jamais l'inverse.
        "wms_package_label",
        # Le client propriétaire de l'article (`wms_owner_id`), que la
        # recherche par référence lit (CDC v3 §12.1).
        "wms_security",
    ],
    "data": [
        "data/wms_reception_listing_sequence.xml",
        "views/wms_reception_listing_views.xml",
        "views/wms_reception_listing_wizard_views.xml",
        "views/wms_reception_listing_line_add_views.xml",
        "views/res_config_settings_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
