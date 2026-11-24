# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "3PL Billing Engine",
    "summary": (
        "Four-tariff 3PL billing: storage (month-end reduced rate: none, "
        "last 7 or 10 days, or fixed day), handling, insurance, forfait"
    ),
    "version": "20.0.3.12.5",
    "author": "Qamar Soft",
    "license": "AGPL-3",
    "category": "Warehouse",
    "depends": [
        "contract_variable_quantity",
        # Une résiliation borne la facturation (is_terminated, terminate_date).
        "contract_termination",
        # La notification de fin de mois déclare un mail.template.
        "mail",
        "wms_reception_valuation",
        "wms_stock_snapshot",
        # TASK-058 (cycle 1, F-1): _compute_late_entry_qty now anchors the
        # "first month of storage" on wms.pallet.reception_datetime
        # (TASK-051) instead of a period-local move heuristic.
        "wms_pallet",
        "wms_security",
    ],
    "data": [
        "security/wms_billing_groups.xml",
        "security/contract_portal_access.xml",
        "data/decimal_precision_data.xml",
        "data/wms_billing_cron.xml",
        "data/wms_contract_alert_cron.xml",
        "data/wms_disarm_oca_invoice_cron.xml",
        "data/mail_templates.xml",
        "data/auditlog_pallet_valuation_data.xml",
        "data/wms_billing_products.xml",
        "views/wms_tariff_config_views.xml",
        "views/wms_billing_snapshot_views.xml",
        "views/wms_billing_stock_basis_views.xml",
        "views/contract_line_views.xml",
        "views/wms_service_views.xml",
        "views/contract_contract_views.xml",
        "views/res_partner_views.xml",
        "views/res_company_views.xml",
        "views/account_move_views.xml",
        "views/wms_pallet_valuation_views.xml",
        "views/menu.xml",
        "report/report_invoice.xml",
        'security/ir.access.csv',
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
