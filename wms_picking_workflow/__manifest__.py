# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
{
    "name": "Picking Workflow — Reception and Shipment Validation",
    "version": "20.0.2.1.0",
    "author": "Qamar Soft",
    "category": "Inventory/Warehouse",
    "license": "LGPL-3",
    "summary": (
        "One approval per reception or shipment, plus the final reception "
        "validation above a threshold, using OCA base_tier_validation."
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
