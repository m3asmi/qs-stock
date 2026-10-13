{
    "name": "3PL Security",
    "summary": "Niveaux Exploitation et Facturation (logique Odoo) et groupes d'acte",
    "version": "20.0.3.2.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": ["stock", "account"],
    "data": [
        "security/wms_action_groups.xml",
        "security/wms_profile_groups.xml",
        "views/wms_menus.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
