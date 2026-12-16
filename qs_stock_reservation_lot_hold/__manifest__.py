# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "QS Stock Commitments - Lot Hold",
    "summary": "A lot reserved by a stock commitment can be held, blocked or recalled: "
    "the commitment's reservation of the lot is freed and the commitment says so. "
    "The committed stock availability counts a lot on hold as held.",
    "version": "20.0.1.1.0",
    "category": "Inventory",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "AGPL-3",
    "application": False,
    "installable": True,
    "auto_install": True,
    "depends": ["qs_stock_reservation", "qs_lot_hold"],
    "data": ["views/qs_stock_commitment_availability_views.xml"],
}
