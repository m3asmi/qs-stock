# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
{
    "name": "Picking Workflow — N1/N2/N3 Tier Validation",
    "version": "19.0.2.0.0",
    "author": "Qamar Soft",
    "category": "Inventory/Warehouse",
    "license": "AGPL-3",
    "summary": (
        "Hierarchical N1/N2/N3 approval workflow on reception "
        "and shipping pickings using OCA base_tier_validation."
    ),
    "depends": [
        "stock",
        "stock_picking_tier_validation",
        "auditlog",
        "wms_reception_valuation",
        "wms_security",
    ],
    "data": [
        "security/wms_picking_workflow_groups.xml",
        "data/tier_definition_data.xml",
        "data/auditlog_rule_data.xml",
        "data/auditlog_res_company_data.xml",
        "views/stock_picking_views.xml",
        "views/res_config_settings_views.xml",
    ],
    "installable": True,
    "auto_install": False,
}
