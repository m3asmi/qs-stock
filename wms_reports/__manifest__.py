# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "QWeb Reports",
    "summary": (
        "Delivery note with product photo and owner filter, carrier note, "
        "per-client stock and expedition XLSX reports"
    ),
    "version": "19.0.2.0.0",
    "author": "Qamar Soft",
    "category": "Warehouse Management",
    "license": "AGPL-3",
    "depends": [
        "stock",
        "stock_picking_report_valued",
        "report_xlsx",
        "mail",
        "stock_owner_restriction",
        # TASK-084 : wms.pallet est la seule source de l'unité
        # logistique (docs/plans/phase8_dossier_integration.md) — le BL lit
        # ses champs, il ne les recalcule jamais.
        "wms_pallet",
        # Le rapport « Stock par client » à une date passée n'a pas d'autre
        # source honnête : stock.quant ignore le contexte to_date sur le
        # socle 19.0 (voir wms_report_stock_by_client.py), seule
        # wms.stock.snapshot._compute_qty_at_date reconstitue un stock
        # historique à partir des stock.move.line 'done'.
        "wms_stock_snapshot",
    ],
    "data": [
        "security/ir.model.access.csv",
        "data/mail_templates.xml",
        "data/ir_cron.xml",
        "wizard/wms_report_stock_wizard_views.xml",
        "wizard/wms_report_expedition_wizard_views.xml",
        "report/wms_report_delivery_note.xml",
        "report/wms_report_carrier_note.xml",
        "report/wms_report_stock_by_client.xml",
        "report/wms_report_expedition_by_client.xml",
        "views/stock_picking_views.xml",
        "views/ir_actions_report_menus.xml",
    ],
    "installable": True,
}
