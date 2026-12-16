{
    "name": "3PL Security",
    "summary": "Niveaux Exploitation et Facturation (logique Odoo) et groupes d'acte",
    "version": "20.0.3.7.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    # AGPL-3: depends on stock_account_valuation_report (AGPL-3).
    "license": "AGPL-3",
    "depends": [
        "stock",
        "account",
        "stock_inventory",
        "stock_account_valuation_report",
        # Écran standard d'où le niveau Commercial invite un client au portail
        # (décision de l'exploitant du 2026-10-27).
        "contacts",
    ],
    "data": [
        "security/wms_action_groups.xml",
        "security/wms_profile_groups.xml",
        "views/wms_menus.xml",
        "views/stock_inventory_views.xml",
        "views/product_product_views.xml",
        "views/product_template_views.xml",
        "views/res_company_views.xml",
        'security/ir.access.csv',
    ],
    "post_init_hook": "post_init_hook",
    "installable": True,
}
