# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Reception Control",
    "summary": "Fiche digitale de contrôle de réception avec statuts par "
    "palette",
    "version": "20.0.2.5.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    # wms_reception_valuation, wms_picking_workflow et wms_location_engine
    # restent optionnels (TASK-062). La surcharge compose avec leur chaîne
    # quand ils sont installés, sans rendre la configuration réduite invalide.
    "depends": [
        "stock",
        "mail",
        "wms_pallet",
        "wms_reception_listing",
        # Une palette non conforme entre dans la zone de quarantaine
        # (décision du 11 octobre 2026).
        "wms_relay_zone",
        # Le lecteur de la fiche mobile écoute son BarcodePlugin (tâche 523).
        "barcodes",
    ],
    "data": [
        "data/wms_reception_control_sequence.xml",
        "data/wms_oversize_digest_cron.xml",
        "views/res_config_settings_views.xml",
        "views/wms_pallet_views.xml",
        "views/wms_reception_control_views.xml",
        "views/wms_reception_control_mobile.xml",
        "views/stock_picking_views.xml",
        "views/res_partner_views.xml",
        "views/wms_reception_listing_views.xml",
        "wizards/wms_reception_arrival_views.xml",
        "report/wms_reception_slip.xml",
        'security/ir.access.csv',
    ],
    "assets": {
        "web.assets_backend": [
            "wms_reception_control/static/src/pallet_scan/pallet_scan_widget.xml",
            "wms_reception_control/static/src/pallet_scan/pallet_scan_widget.js",
        ],
    },
    "installable": True,
}
