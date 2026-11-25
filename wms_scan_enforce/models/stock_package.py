# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""One row-version mutex for a pallet's stock and reservation changes."""

from odoo import models


class StockPackage(models.Model):
    _inherit = "stock.package"

    def _wms_lock_alternative_packages(self, nowait=False, additional_eligible=None):
        """Lock eligible packages in id order, including across pickings.

        A no-op UPDATE creates a row version. Under PostgreSQL repeatable read,
        a stale competing transaction must retry rather than reserve from an
        old view of the candidate's quants. A dynamically discovered package
        uses NOWAIT so it cannot invert an earlier package lock order.
        """
        packages = self.sudo()
        operation_types = self.env["stock.picking.type"].sudo()
        has_control = "wms_outbound_control_required" in operation_types._fields
        eligible_companies = {}
        # An installed companion may already know that a source/result package
        # belongs to a protected preparation before stock supplies a company.
        # The explicit set never expands beyond this call's package recordset.
        eligible_packages = set(((additional_eligible or self.browse()) & self).ids)
        for package in packages.browse(sorted(packages.ids)):
            company = package.wms_pallet_id.company_id or package.company_id
            if not company.wms_3pl:
                continue
            if company.id not in eligible_companies:
                domain = [("company_id", "=", company.id)]
                alternative = operation_types.search_count(
                    domain + [("wms_alternative_approval", "=", True)]
                )
                control = has_control and operation_types.search_count(
                    domain + [("wms_outbound_control_required", "=", True)]
                )
                eligible_companies[company.id] = bool(alternative or control)
            if eligible_companies[company.id]:
                eligible_packages.add(package.id)

        # Disabling the last operation-type flag must not release the mutex
        # around plans and proposals which the server still accepts. Resolve
        # references afresh on every call, including uncommitted proposals.
        uncovered = sorted(set(packages.ids) - eligible_packages)
        if uncovered:
            self.env.cr.execute("""
                SELECT DISTINCT (part.value->>0)::integer AS package_id
                FROM stock_move AS move
                CROSS JOIN LATERAL jsonb_array_elements(
                    CASE
                        WHEN jsonb_typeof(move.wms_alternative_plan_snapshot) = 'array'
                        THEN move.wms_alternative_plan_snapshot
                        ELSE '[]'::jsonb
                    END
                ) AS part(value)
                WHERE (part.value->>0)::integer = ANY(%s)
                UNION
                SELECT original_package_id
                FROM wms_alternative_pallet_proposal
                WHERE original_package_id = ANY(%s)
                UNION
                SELECT proposed_package_id
                FROM wms_alternative_pallet_proposal
                WHERE proposed_package_id = ANY(%s)
            """, [uncovered, uncovered, uncovered])
            eligible_packages.update(row[0] for row in self.env.cr.fetchall())

        for package in packages.browse(sorted(eligible_packages)):
            if not package.exists():
                continue
            if nowait:
                self.env.cr.execute(
                    "SELECT id FROM stock_package WHERE id = %s FOR UPDATE NOWAIT",
                    [package.id],
                )
            self.env.cr.execute(
                "UPDATE stock_package SET write_date = write_date WHERE id = %s",
                [package.id],
            )
