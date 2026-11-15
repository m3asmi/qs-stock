# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Remove the old stricter duplicate index before the ORM installs its successor."""

from odoo.tools import sql


def migrate(cr, version):
    if not version:
        return
    # Odoo 20 keeps an existing index without an ORM comment, even when its
    # declaration changed. Drop the old key before _auto_init creates the new
    # partial index on the newly added normalized pallet-reference column.
    sql.drop_index(
        cr,
        "wms_reception_listing_line_imported_duplicate_uniq",
        "wms_reception_listing_line",
    )
