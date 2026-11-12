# Copyright (C) 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""The OCA barcode generator leaves wms.pallet.

The pallet barcode is its reference (``_generate_pallet_barcode``): the
generator was never used. Its two columns are dropped; a pallet still
carrying a rule or a base stops the upgrade with the count, changing
nothing, for a person to look at first.
"""

from psycopg2 import sql

from odoo.exceptions import UserError
from odoo.tools.sql import column_exists

PALLET_COLUMNS = ("barcode_rule_id", "barcode_base")


def _pallet_values(cr):
    """Pallets that still carry a generator rule or base."""
    present = [col for col in PALLET_COLUMNS if column_exists(cr, "wms_pallet", col)]
    if not present:
        return 0, present
    conditions = []
    if "barcode_rule_id" in present:
        conditions.append(sql.SQL("barcode_rule_id IS NOT NULL"))
    if "barcode_base" in present:
        conditions.append(sql.SQL("COALESCE(barcode_base, 0) != 0"))
    cr.execute(
        sql.SQL("SELECT count(*) FROM wms_pallet WHERE {}").format(
            sql.SQL(" OR ").join(conditions)
        )
    )
    return cr.fetchone()[0], present


def migrate(cr, version):
    if not version:
        return
    count, present = _pallet_values(cr)
    if count:
        raise UserError(
            f"wms_pallet 20.0.3.0.0: {count} pallet(s) still carry a barcode rule "
            "or base (wms_pallet.barcode_rule_id, barcode_base). The pallet barcode "
            "is its reference: clear these values or keep the previous version."
        )
    for column in present:
        cr.execute(
            sql.SQL("ALTER TABLE wms_pallet DROP COLUMN {}").format(sql.Identifier(column))
        )
