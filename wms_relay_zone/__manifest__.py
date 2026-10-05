{
    "name": "Relay Zone",
    "summary": "Zones relais (passage/réception/transfert/quarantaine/DLC) et revue quotidienne obligatoire",
    "version": "19.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": [
        "stock",
        "mail",
        "wms_pallet",
    ],
    "data": [
        "security/ir.model.access.csv",
        "data/ir_cron.xml",
        "data/mail_templates.xml",
        "views/wms_relay_zone_views.xml",
        "views/res_config_settings_views.xml",
    ],
    "installable": True,
}
