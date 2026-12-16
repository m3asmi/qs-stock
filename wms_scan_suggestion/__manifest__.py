# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Scan Suggestion",
    "summary": "Proposition d'emplacement et son motif dans l'écran de scan "
    "de réception et de rangement interne armé",
    "version": "20.0.2.1.0",
    "category": "Warehouse Management",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "website": "",
    "depends": [
        # L'écran de scan que l'opérateur tient en main.
        "stock_barcodes",
        # Le moteur qui propose et explique.
        "wms_location_engine",
        # La palette, que le moteur prend en entrée, et son colis scanné.
        "wms_pallet",
        # Le libellé de niveau scanné, résolu en position.
        "wms_warehouse_plan",
        # Le scan bloquant du rangement interne, la preuve de la destination
        # scannée et la destination que retient la fiche de contrôle
        # (``wms_reception_control``, dont il dépend).
        "wms_scan_enforce",
    ],
    "data": [
        "views/stock_barcodes_read_picking_views.xml",
    ],
    "installable": True,
}
