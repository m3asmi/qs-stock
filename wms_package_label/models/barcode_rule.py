# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).

from odoo import fields, models


class BarcodeRule(models.Model):
    """Extend barcode.rule encoding to include Code 128 for SSCC/pallet labels.

    The CE 19 barcode.rule only defines any/ean13/ean8/upca in its Selection.
    We add code128 so the SSCC pallet rule in data/barcode_rule.xml installs
    cleanly and generate_barcode() can call barcode.get_barcode_class('code128').
    """

    _inherit = "barcode.rule"

    encoding = fields.Selection(
        selection_add=[
            ("code128", "Code 128"),
        ],
        ondelete={"code128": "cascade"},
    )
