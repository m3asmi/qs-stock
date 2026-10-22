# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "QS Stock Commitments",
    "summary": "Commitment of a product and its lots to an order, a file or a study, "
    "weeks before the manufacturing order that takes it over.",
    "version": "20.0.1.2.2",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "AGPL-3",
    "application": False,
    "installable": True,
    "depends": ["mail", "stock", "stock_reserve", "stock_restrict_lot"],
    "data": [
        "security/qs_stock_reservation_groups.xml",
        "security/ir.access.csv",
        "data/ir_sequence.xml",
        "data/mail_activity_type.xml",
        "data/ir_cron.xml",
        "views/qs_stock_commitment_views.xml",
        "views/qs_stock_commitment_availability_views.xml",
        "views/res_config_settings_views.xml",
    ],
}
