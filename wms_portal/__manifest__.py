# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "Owner-Scoped Client Portal",
    "summary": "3PL client portal: real-time stock view + downloadable history (XLSX/PDF)",
    "version": "20.0.2.0.1",
    "category": "Inventory/Inventory",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    # `wms_stock_snapshot` porte `_compute_qty_at_date`, seule source honnête
    # d'un stock à une date passée : `stock.quant` ignore `to_date` sur le
    # socle 19.0 et rendrait le stock du jour sous une date ancienne.
    "depends": [
        "portal",
        # La carte « Discuss » du portail est traduite ici : portal_discuss
        # (déjà installé avec mail et portal) doit être chargé avant.
        "portal_discuss",
        "stock",
        "stock_owner_restriction",
        "report_xlsx",
        "wms_stock_snapshot",
        "wms_warehouse_plan",
    ],
    "data": [
        "data/portal_entry_data.xml",
        "report/report_stock_history.xml",
        "views/portal_templates.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
