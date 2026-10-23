{
    "name": "3PL Security",
    "summary": "Niveaux Exploitation et Facturation (logique Odoo) et groupes d'acte",
    "version": "20.0.3.3.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": ["stock", "account", "stock_inventory"],
    "data": [
        "security/wms_action_groups.xml",
        "security/wms_profile_groups.xml",
        "views/wms_menus.xml",
        "views/stock_inventory_views.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
