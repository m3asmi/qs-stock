# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

{
    "name": "Picking Strategy",
    "summary": "Sélecteur « Stratégie de préparation » sur le bon de sortie",
    "version": "20.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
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
