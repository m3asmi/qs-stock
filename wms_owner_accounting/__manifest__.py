# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
{
    "name": "Owner Accounting",
    "summary": "Garantie comptable : la marchandise des clients n'entre "
    "jamais au bilan de l'entrepôt",
    "version": "20.0.2.1.0",
    "category": "Inventory/Warehouse",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    # Aucune nouvelle dépendance au-delà de ce qui est déjà installé (TASK-063,
    # Simplicity Budget). La garantie repose sur le mécanisme natif de
    # stock_account ; stock_owner_restriction fournit le seul signal
    # structurel disponible ("ce type d'opération porte un owner") sans
    # ajouter de champ.
    "depends": ["stock", "stock_account", "stock_owner_restriction", "wms_security"],
    "data": [
        "data/consignment_settings.xml",
        "views/stock_quant_views.xml",
    ],
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": False,
}
