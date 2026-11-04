# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
{
    "name": "QS Stock Lot Asset",
    "summary": "Link a fixed asset to the serial number of its machine, and list the assets "
    "whose serial number was delivered to a customer, to be disposed of.",
    "version": "20.0.1.0.0",
    "category": "Accounting/Accounting",
    "author": "Qamar Soft",
    "website": "https://github.com/m3asmi/qs-socle",
    "license": "AGPL-3",
    "application": False,
    "installable": True,
    "depends": ["stock", "account_asset_management"],
    "excludes": ["account_asset"],
    "data": [
        "security/ir.access.csv",
        "views/account_asset_views.xml",
        "views/stock_lot_views.xml",
    ],
}
