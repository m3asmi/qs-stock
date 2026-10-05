{
    "name": "3PL Security",
    "summary": "Niveaux Exploitation et Facturation (logique Odoo) et groupes d'acte",
    "version": "19.0.3.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "depends": ["stock", "account"],
    "data": [
        "security/wms_action_groups.xml",
        "security/wms_profile_groups.xml",
        "security/ir.model.access.csv",
        "views/wms_menus.xml",
    ],
    "installable": True,
}
