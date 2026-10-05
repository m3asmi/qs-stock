# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "Warehouse Plan",
    "summary": "Physical chambers, depth bounds, and inactive cold-system positions",
    "version": "19.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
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
        "security/ir.model.access.csv",
        # L'action de l'assistant précède la fiche chambre, qui la référence.
        "views/wms_location_generator_views.xml",
        "views/wms_chamber_views.xml",
        "views/stock_location_views.xml",
    ],
    "installable": True,
}
