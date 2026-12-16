{
    "name": "Relay Zone",
    "summary": (
        "Zones relais (passage/réception/transfert/quarantaine/DLC) et revue quotidienne "
        "obligatoire"
    ),
    "version": "20.0.2.1.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "depends": [
        "stock",
        "mail",
        "wms_pallet",
    ],
    "data": [
        "security/wms_relay_zone_groups.xml",
        "data/ir_cron.xml",
        "data/mail_templates.xml",
        "data/mail_activity_type.xml",
        "views/wms_relay_zone_views.xml",
        "views/res_config_settings_views.xml",
        "views/wms_quarantine_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
