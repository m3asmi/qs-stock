# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Location Proposal Engine",
    "summary": "Socle du moteur de proposition d'emplacement et ses cinq "
    "critères durs",
    "version": "20.0.2.1.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "depends": [
        "stock",
        "wms_pallet",
        "stock_location_fill_state",
        "stock_location_zone",
        "stock_location_position",
    ],
    "data": [
        "views/product_template_views.xml",
        "views/wms_location_engine_views.xml",
    ],
    "installable": True,
}
