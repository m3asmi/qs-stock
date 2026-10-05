# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "WMS Optimizer",
    "summary": "Compactage et réorganisation d'entrepôt : propositions "
    "quotidiennes/hebdomadaires de transfert",
    "version": "19.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": [
        "stock",
        "wms_pallet",
        "wms_location_engine",
        "wms_warehouse_plan",
    ],
    "data": [
        "security/ir.model.access.csv",
        "data/ir_cron.xml",
        "views/wms_reorg_plan_views.xml",
        "views/wms_reorg_release_room_wizard_views.xml",
    ],
    "installable": True,
}
