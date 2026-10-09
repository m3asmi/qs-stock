# Copyright (C) 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Batch pallet label print order (TASK-072, G-15 / G-16).

UAT-25 requires labels for a rack destined P1..P10 to print in reverse of the
final placement order (P10, P9, ... P1): the pallet destined for the back of
the rack must be handled first by the cariste. UAT-24 requires the label
itself to never carry an emplacement (see report/package_label_report.xml).

Scope note (domain vocabulary): this wizard reads `stock.package` records to
build a print sequence -- it only *reads* the identity a Palette exposes
through `stock.package` (the Pallet reference data / Référentiel palette
proper lives in `wms.pallet`, a model this module has no manifest dependency
on and never writes to). It also deliberately does not compute, rank, or
touch the Location proposal engine (moteur de proposition d'emplacement):
depth and direction are read off `stock.location` exactly as they were left
by whatever proposed the pallet's destination; this wizard only orders an
already-decided batch for printing.
"""

from odoo import api, fields, models
from odoo.exceptions import UserError


class WmsPackageLabelPrintWizard(models.TransientModel):
    _name = "wms.package.label.print.wizard"
    _description = "Batch pallet label print, ordered by racking depth"

    package_ids = fields.Many2many(
        comodel_name="stock.package",
        string="Packages",
        help="Packages to print as one ordered batch. Printing a single "
        "package still uses the plain 'Pallet Label' report action "
        "directly -- this wizard is only invoked for batch prints.",
    )
    has_unknown_depth = fields.Boolean(
        string="Some packages have no known depth",
        compute="_compute_unknown_depth_summary",
    )
    unknown_depth_count = fields.Integer(
        string="Packages with unknown depth",
        compute="_compute_unknown_depth_summary",
    )

    @api.depends("package_ids")
    def _compute_unknown_depth_summary(self):
        for wizard in self:
            unresolved = wizard._packages_with_unknown_depth()
            wizard.unknown_depth_count = len(unresolved)
            wizard.has_unknown_depth = bool(unresolved)

    # -- depth resolution -------------------------------------------------
    def _resolve_target_depth(self, location):
        """Return the target depth of `location`, or None when it cannot be
        established.

        Decision 18 of the design snapshot resolves depth through a registry
        cascade rather than a hard manifest dependency: `wms_depth_position`
        (added by wms_warehouse_plan/TASK-071) is authoritative whenever it
        exists in the registry at all; failing that, `posy` (added by the
        optional OCA module stock_location_position, already read as a depth
        coordinate by wms_location_engine's C10 criterion) is used the same
        way. Neither field is declared in this module's `depends`, so both
        reads are guarded by `in location._fields` -- an unguarded read of
        either would break the isolated `wms_package_label-only`
        install this task must keep green, where neither optional module is
        present. A depth of zero -- the field default on both candidates,
        and below the minimum valid structured position P01 (INV-099) -- is
        treated as "not set", exactly like the field being entirely absent.
        """
        if not location:
            return None
        if "wms_depth_position" in location._fields:
            depth = location.wms_depth_position
        elif "posy" in location._fields:
            depth = location.posy
        else:
            return None
        return depth if depth and depth > 0 else None

    def _resolve_print_direction(self, location):
        """Resolve chamber direction without a hard TASK-071 dependency."""
        chamber = self._chamber_of(location)
        if chamber and "wms_chamber_location_ids" in chamber._fields:
            declared = chamber.wms_chamber_location_ids.filtered(
                "wms_print_direction"
            ).sorted(
                "id"
            )
            if declared:
                return declared[0].wms_print_direction

        ancestor = location
        while ancestor:
            if ancestor.wms_print_direction:
                return ancestor.wms_print_direction
            ancestor = ancestor.location_id
        return "mur_vers_couloir"

    def _chamber_of(self, location):
        """Return TASK-071's chamber only when its optional field is loaded."""
        if location and "wms_chamber_id" in location._fields:
            return location.wms_chamber_id
        return False

    def _destination_location(self, pkg):
        """Return the location print-order resolution must treat as `pkg`'s
        target (TASK-072 repair cycle 1).

        On the real FLOW-067 path (task Assumptions, reception step 5), batch
        printing happens *before* putaway: `pkg.location_id` -- an Odoo-core,
        quant-derived, `store=True` compute -- is still the reception
        location for every package in the batch at print time, and a
        reception location carries no depth coordinate. This prefers the
        pallet's already-decided reception-control destination
        (`validated_location_id`, falling back to `suggested_location_id`)
        reached through the same tolerant optional-model cascade already
        used elsewhere in this codebase (e.g. the
        `"wms.location.engine" not in self.env` guard in
        `wms_reception_control_line._suggest_location`), so the isolated
        `wms_package_label-only` install -- where neither
        `wms_pallet` nor `wms_reception_control` is registered -- keeps
        resolving `pkg.location_id` exactly as before. It only *reads* an
        already-decided destination; it never calls, recomputes, or ranks
        the Location proposal engine.
        """
        if "wms.pallet" in self.env and "wms.reception.control.line" in self.env:
            pallet = self.env["wms.pallet"].search(
                [("package_id", "=", pkg.id)], limit=1
            )
            if pallet:
                line = self.env["wms.reception.control.line"].search(
                    [("pallet_id", "=", pallet.id)], limit=1
                )
                if line:
                    destination = (
                        line.validated_location_id or line.suggested_location_id
                    )
                    if destination:
                        return destination
        return pkg.location_id

    def _rack_of(self, location):
        """Group packages by the rack that holds their depth positions.

        No new field or model is introduced for this: the existing location
        hierarchy (a rack location parenting its depth-position locations)
        already expresses it, and a multi-rack batch must never interleave
        racks with one another."""
        chamber = self._chamber_of(location)
        parent = location.location_id
        # Different TASK-071 chambers may share the same warehouse parent;
        # installations without TASK-071 retain parent/rack grouping.
        return (chamber.id if chamber else 0, parent.id if parent else 0)

    # -- batch ordering -----------------------------------------------------
    # The order is a function of the packages alone, computed on the model:
    # the reception prints (listing, reception, control sheet) reuse it
    # without saving a wizard (stock.package._wms_action_print_labels).
    def _packages_with_unknown_depth(self):
        return self._unknown_depth_packages(self.package_ids)

    @api.model
    def _unknown_depth_packages(self, packages):
        return packages.filtered(
            lambda pkg: self._resolve_target_depth(self._destination_location(pkg))
            is None
        )

    def _sorted_package_ids(self):
        self.ensure_one()
        return self._depth_ordered_ids(self.package_ids)

    @api.model
    def _depth_ordered_ids(self, packages):
        """INV-101: the print order of a batch is deterministic and derives
        only from target depth and the chamber's declared direction; two
        computations of the same batch return the same sequence.

        Packages whose depth cannot be resolved are never interleaved into
        the sorted run -- they are appended last, in the natural order of
        the packages, per the task's own resolved decision on partially
        informed batches. A batch spanning several racks is sorted rack by
        rack, each rack independently, never mixed with another."""
        unresolved = self._unknown_depth_packages(packages)
        resolved = packages - unresolved

        racks_in_order = []
        packages_by_rack = {}
        for pkg in resolved:
            rack_key = self._rack_of(self._destination_location(pkg))
            if rack_key not in packages_by_rack:
                packages_by_rack[rack_key] = []
                racks_in_order.append(rack_key)
            packages_by_rack[rack_key].append(pkg)

        ordered_ids = []
        for rack_key in racks_in_order:
            rack_packages = packages_by_rack[rack_key]
            direction = self._resolve_print_direction(
                self._destination_location(rack_packages[0])
            )
            wall_to_corridor = direction != "couloir_vers_mur"

            def _print_order_key(pkg, wall_to_corridor=wall_to_corridor):
                depth = self._resolve_target_depth(self._destination_location(pkg))
                # Tie-break is always ascending by pallet reference (name),
                # regardless of direction, so INV-101 determinism holds even
                # for two pallets sharing one depth.
                return (-depth if wall_to_corridor else depth, pkg.name)

            ordered_ids.extend(
                pkg.id for pkg in sorted(rack_packages, key=_print_order_key)
            )

        # A Many2many relation has no sequence column: its in-memory command
        # order can disappear between the form and Print RPCs. Define
        # "natural order" durably as stock.package's model order instead.
        naturally_ordered_unresolved = self.env["stock.package"].search(
            [("id", "in", unresolved.ids)]
        )
        ordered_ids.extend(naturally_ordered_unresolved.ids)
        return ordered_ids

    def action_print_labels(self):
        self.ensure_one()
        if not self.package_ids:
            raise UserError(self.env._("Select at least one package to print."))
        return self._print_action(self.package_ids)

    @api.model
    def _print_action(self, packages):
        """The 'Pallet Label' report action for `packages`, in depth order."""
        report = self.env.ref("wms_package_label.action_report_package_pallet_label")
        return report.report_action(self._depth_ordered_ids(packages))
