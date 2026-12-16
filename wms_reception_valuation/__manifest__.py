# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Reception Valuation",
    "summary": "Declared value and insurance estimation on incoming pickings",
    "version": "20.0.3.2.0",
    "category": "Inventory/Warehouse",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    # TASK-055 : dépendance additive — wms_valeur_declaree/wms_montant_assurance
    # deviennent des agrégats des palettes de la réception (INV-034).
    # wms_security : droit d'exception (group_declared_value_after_validation) de la
    # restriction d'écriture posée à la validation de la réception
    # (écart 13, « Geler la valeur déclarée »).
    "depends": ["stock", "wms_pallet", "wms_security"],
    "data": [
        "data/wms_missing_value_cron.xml",
        "views/res_config_settings_views.xml",
        "views/stock_picking_views.xml",
        "views/wms_pallet_views.xml",
    ],
    "installable": True,
    "application": False,
}
