# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
{
    "name": "Owner-Scoped Client Portal",
    "summary": "3PL client portal: real-time stock view + downloadable history (XLSX/PDF)",
    "version": "19.0.2.0.0",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "LGPL-3",
    # `wms_stock_snapshot` porte `_compute_qty_at_date`, seule source honnête
    # d'un stock à une date passée : `stock.quant` ignore `to_date` sur le
    # socle 19.0 et rendrait le stock du jour sous une date ancienne.
    "depends": [
        "portal",
        "stock",
        "stock_owner_restriction",
        "stock_quantity_history_location",
        "report_xlsx",
        "wms_stock_snapshot",
        "wms_warehouse_plan",
    ],
    "data": [
        "security/wms_portal_security.xml",
        "security/ir.model.access.csv",
        "report/report_stock_history.xml",
        "views/portal_templates.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
