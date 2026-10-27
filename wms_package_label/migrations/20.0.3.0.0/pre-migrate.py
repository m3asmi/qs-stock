# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Pallet numbering moves to qs_stock_pallet (decision of 27 October 2026).

The OCA barcode generator leaves stock.package: its two columns are dropped,
and the SSCC pallet rule goes with the « Code 128 » encoding this module
added. Nothing is dropped silently: a package carrying a rule or a base, a
Code 128 rule this module did not install, or any record pointing to a Code 128
rule stops the upgrade with the count, for a person to look at first.
"""

from psycopg2 import sql

from odoo.exceptions import UserError
from odoo.tools.sql import column_exists

PACKAGE_COLUMNS = ("barcode_rule_id", "barcode_base")


def _package_values(cr):
    """Packages that still carry a generator rule or base."""
    present = [col for col in PACKAGE_COLUMNS if column_exists(cr, "stock_package", col)]
    if not present:
        return 0, present
    conditions = []
    if "barcode_rule_id" in present:
        conditions.append(sql.SQL("barcode_rule_id IS NOT NULL"))
    if "barcode_base" in present:
        conditions.append(sql.SQL("COALESCE(barcode_base, 0) != 0"))
    cr.execute(
        sql.SQL("SELECT count(*) FROM stock_package WHERE {}").format(
            sql.SQL(" OR ").join(conditions)
        )
    )
    return cr.fetchone()[0], present


def _foreign_code128_rules(cr):
    """Code 128 rules other than the SSCC pallet rule of this module."""
    cr.execute(
        """
        SELECT count(*)
          FROM barcode_rule rule
         WHERE rule.encoding = 'code128'
           AND NOT EXISTS (
               SELECT 1 FROM ir_model_data imd
                WHERE imd.model = 'barcode.rule' AND imd.res_id = rule.id
                  AND imd.module = 'wms_package_label'
                  AND imd.name = 'barcode_rule_sscc_pallet')
        """
    )
    return cr.fetchone()[0]


def _other_external_ids(cr):
    """External IDs of other modules on a Code 128 rule (no foreign key shows them)."""
    cr.execute(
        """
        SELECT imd.module || '.' || imd.name
          FROM ir_model_data imd
          JOIN barcode_rule rule ON rule.id = imd.res_id
         WHERE imd.model = 'barcode.rule'
           AND rule.encoding = 'code128'
           AND (imd.module, imd.name) != ('wms_package_label', 'barcode_rule_sscc_pallet')
         ORDER BY 1
        """
    )
    return [row[0] for row in cr.fetchall()]


def _code128_references(cr):
    """Records pointing to a Code 128 rule, by column.

    Only stock_package.barcode_rule_id is left out: _package_values has
    already checked it. Any other column, on stock_package too, counts.
    """
    cr.execute(
        """
        SELECT cl.relname, att.attname
          FROM pg_constraint con
          JOIN pg_class cl ON cl.oid = con.conrelid
          JOIN pg_attribute att
            ON att.attrelid = con.conrelid AND att.attnum = con.conkey[1]
         WHERE con.contype = 'f'
           AND con.confrelid = 'barcode_rule'::regclass
           AND (cl.relname, att.attname) != ('stock_package', 'barcode_rule_id')
        """
    )
    found = []
    for table, column in cr.fetchall():
        cr.execute(
            sql.SQL(
                "SELECT count(*) FROM {t} WHERE {c} IN "
                "(SELECT id FROM barcode_rule WHERE encoding = 'code128')"
            ).format(t=sql.Identifier(table), c=sql.Identifier(column))
        )
        count = cr.fetchone()[0]
        if count:
            found.append(f"{table}.{column}: {count}")
    return found


def migrate(cr, version):
    if not version:
        return
    count, present = _package_values(cr)
    if count:
        raise UserError(
            f"wms_package_label 20.0.3.0.0: {count} package(s) still carry a barcode "
            "rule or base (stock_package.barcode_rule_id, barcode_base). Pallet "
            "numbering now comes from qs_stock_pallet: clear these values or keep "
            "the previous version."
        )
    foreign = _foreign_code128_rules(cr)
    if foreign:
        raise UserError(
            f"wms_package_label 20.0.3.0.0: {foreign} barcode rule(s) use the Code 128 "
            "encoding, which leaves with this version, and were not installed by this "
            "module: change their encoding or keep the previous version."
        )
    references = _code128_references(cr)
    if references:
        raise UserError(
            "wms_package_label 20.0.3.0.0: the Code 128 barcode rules are removed "
            "with this version, but records still point to them: "
            + ", ".join(references)
        )
    external_ids = _other_external_ids(cr)
    if external_ids:
        raise UserError(
            "wms_package_label 20.0.3.0.0: the Code 128 barcode rules are removed "
            "with this version, but other modules name them: " + ", ".join(external_ids)
        )
    for column in present:
        cr.execute(
            sql.SQL("ALTER TABLE stock_package DROP COLUMN {}").format(sql.Identifier(column))
        )
