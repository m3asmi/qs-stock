# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Picking Strategy",
    "summary": "Sélecteur « Stratégie de préparation » sur le bon de sortie",
    "version": "19.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    "depends": [
        "stock",
        "wms_pallet",
        "stock_restrict_lot",
        "stock_picking_filter_lot",
        "stock_owner_restriction",
    ],
    "data": [
        "views/stock_picking_views.xml",
    ],
    "installable": True,
}
