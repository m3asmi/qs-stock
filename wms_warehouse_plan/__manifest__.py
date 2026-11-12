# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Warehouse Plan",
    "summary": "Physical chambers, depth bounds, and inactive cold-system positions",
    "version": "20.0.2.1.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "depends": [
        "stock",
        "wms_location_engine",
        # Le générateur écrit lui-même `is_zone` et les coordonnées de position :
        # les obtenir par transitivité via `wms_location_engine` marcherait
        # aujourd'hui et casserait le jour où cette dépendance changerait.
        "stock_location_zone",
        "stock_location_fill_state",
        "stock_location_position",
    ],
    "data": [
        # L'action de l'assistant précède la fiche chambre, qui la référence.
        "views/wms_location_generator_views.xml",
        "views/wms_chamber_views.xml",
        "views/stock_location_views.xml",
        "views/level_label_actions.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
}
