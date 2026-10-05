# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
{
    "name": "Warehouse 2D Map",
    "version": "19.0.2.0.0",
    "author": "Qamar Soft",
    "summary": "OWL interactive 2D warehouse floor plan with fill-state and owner filtering.",
    "category": "Inventory",
    "depends": [
        "stock",
        "stock_location_position",
        "stock_location_fill_state",
        # Les filtres du plan portent sur la zone et sur la chambre : sans
        # ces deux modules, deux des quatre filtres exigés n'auraient aucune
        # valeur à proposer. `wms_warehouse_plan` fournit aussi le motif
        # d'inactivité, qui grise un emplacement bloqué.
        "stock_location_zone",
        "wms_warehouse_plan",
        "wms_stock_snapshot",
        "web",
    ],
    "data": [
        "security/ir.model.access.csv",
        "report/wms_location_sheet.xml",
        "views/wms_warehouse_map_action.xml",
        "views/wms_warehouse_map_menu.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "wms_warehouse_2d/static/src/scss/warehouse_map.scss",
            "wms_warehouse_2d/static/src/warehouse_map/warehouse_map.xml",
            "wms_warehouse_2d/static/src/warehouse_map/warehouse_map.js",
        ],
    },
    "installable": True,
    "license": "LGPL-3",
}
