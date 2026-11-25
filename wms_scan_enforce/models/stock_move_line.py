# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .stock_picking import (
    _MANUAL_SPLIT_KEEP_CAPABILITY,
    _MANUAL_SPLIT_KEEP_KEY,
    _MANUAL_SPLIT_LINE_IDS_KEY,
    _ISSUE_BACKORDER_SNAPSHOT_KEY,
    _ISSUE_BACKORDER_REASSIGN,
    _ISSUE_BACKORDER_REASSIGN_KEY,
    _SWAP_LOCK_BYPASS,
    _SWAP_LOCK_BYPASS_KEY,
    has_alternative_barcode_finish_guard,
    has_alternative_owner_finish_guard,
    with_first_scan_guard,
)
from .wms_loading_discrepancy import ACCEPT_GROUP
from .wms_alternative_pallet_proposal import alternative_reservation_purpose

_SCANNED_STATES = ("done", "done_forced")
_ISSUE_CANCEL_RELEASE_KEY = "_wms_issue_cancel_release"
_ISSUE_CANCEL_RELEASE = object()


def with_issue_cancel_release(records):
    return records.with_context(**{
        _ISSUE_CANCEL_RELEASE_KEY: _ISSUE_CANCEL_RELEASE,
    })


_ALTERNATIVE_RESERVATION_FIELDS = frozenset({
    "package_id", "result_package_id", "quant_id", "move_id", "picking_id",
    "product_id", "lot_id", "owner_id", "location_id", "quantity", "uom_id",
})


class PalletOverCountError(ValidationError):
    """Une palette comptée, sur ses sorties ouvertes, au-delà de ce qu'elle
    contient (tâche 536). L'écran de scan la montre comme ses autres refus."""


# Le changement de palette d'une ligne est posé par l'écran de scan seul :
# capacité privée, non sérialisable, comme celle du premier scan.
_PALLET_SWAP_GUARD = object()
_PALLET_SWAP_GUARD_KEY = "_wms_scan_enforce_pallet_swap_guard"
_PALLET_SWAP_FIELDS = frozenset(
    (
        "wms_swap_reason",
        "wms_swap_replaced_package_id",
        "wms_swap_user_id",
        "wms_swap_datetime",
        "wms_swap_approval_state",
        "wms_swap_decided_by_id",
        "wms_swap_decided_datetime",
        "wms_issue_report_id",
    )
)


def _check_pallet_swap_guard(records, vals):
    if (
        _PALLET_SWAP_FIELDS.intersection(vals)
        and records.env.context.get(_PALLET_SWAP_GUARD_KEY) is not _PALLET_SWAP_GUARD
        and not (
            alternative_reservation_purpose(records) == "swap"
            and not any(vals.get(name) for name in _PALLET_SWAP_FIELDS)
        )
    ):
        raise AccessError(
            records.env._("The pallet change of a move line is recorded by the scan.")
        )


def _check_swap_lock(records, vals):
    """A line under approval keeps its exit, move and pallet (``quant_id``'s wins in core)."""
    targets = {f: vals[f] for f in ("picking_id", "move_id", "package_id") if f in vals}
    if vals.get("quant_id"):
        targets["package_id"] = records.env["stock.quant"].browse(vals["quant_id"]).package_id.id
    if not targets or records.env.context.get(_SWAP_LOCK_BYPASS_KEY) is _SWAP_LOCK_BYPASS:
        return
    for line in records.filtered("wms_swap_approval_state"):
        if any(line[f].id != (v or False) for f, v in targets.items()):
            raise UserError(records.env._(
                "This pallet change is subject to approval: delete the line in "
                "the detailed operations and scan the pallet again."
            ))


# La palette et l'emplacement lus au rangement sont posés par l'écran de scan
# seul, sous la même sorte de capacité privée.
_PUTAWAY_SCAN_GUARD = object()
_PUTAWAY_SCAN_GUARD_KEY = "_wms_scan_enforce_putaway_scan_guard"
_PUTAWAY_SCAN_FIELDS = frozenset(("wms_scan_package_id", "wms_scan_location_dest_id"))


def _check_putaway_scan_guard(records, vals):
    if (
        _PUTAWAY_SCAN_FIELDS.intersection(vals)
        and records.env.context.get(_PUTAWAY_SCAN_GUARD_KEY)
        is not _PUTAWAY_SCAN_GUARD
    ):
        raise AccessError(
            records.env._("The scanned pallet and location are recorded by the scan.")
        )


# La marque « scannée » d'une ligne n'est posée que par l'écran de scan : la
# règle « une palette ne sort que scannée » la lit (``_wms_scan_pending``). Le
# code en sudo (installation, tâches planifiées) la pose comme avant.
_SCAN_MARK_GUARD = object()
_SCAN_MARK_GUARD_KEY = "_wms_scan_enforce_scan_mark_guard"
_ISSUE_ROOT_SCAN_GUARD = object()
_ISSUE_ROOT_SCAN_KEY = "_wms_scan_enforce_issue_root_scan"


def with_scan_mark_guard(records):
    """La permission de l'écran, sans les valeurs par défaut de marque du
    contexte : une valeur forgée par un appel RPC marquerait sinon les lignes
    que l'écran crée (relecture 19)."""
    context = {
        key: value
        for key, value in records.env.context.items()
        if key not in ("default_barcode_scanned", "default_barcode_scan_state")
    }
    context[_SCAN_MARK_GUARD_KEY] = _SCAN_MARK_GUARD
    return records.with_env(records.env(context=context))


def with_issue_root_scan(records, report):
    """Carry the server-selected photo approval through OCA's line choice."""
    return records.with_context(**{
        _ISSUE_ROOT_SCAN_KEY: (_ISSUE_ROOT_SCAN_GUARD, report.id),
    })


def issue_root_scan_report(records):
    value = records.env.context.get(_ISSUE_ROOT_SCAN_KEY)
    if isinstance(value, tuple) and len(value) == 2 and (
        value[0] is _ISSUE_ROOT_SCAN_GUARD
    ):
        return records.env["wms.pallet.issue.report"].browse(value[1])
    return records.env["wms.pallet.issue.report"]


def _scan_mark_allowed(records):
    return (
        records.env.su
        or records.env.context.get(_SCAN_MARK_GUARD_KEY) is _SCAN_MARK_GUARD
    )


def _has_scan_mark_capability(records):
    return records.env.context.get(_SCAN_MARK_GUARD_KEY) is _SCAN_MARK_GUARD


def _alternative_line_internal(records):
    return bool(
        alternative_reservation_purpose(records)
        or records.env.context.get(_SCAN_MARK_GUARD_KEY) is _SCAN_MARK_GUARD
    )


def _alternative_policy_pickings(records, vals):
    move = records.env["stock.move"].browse(vals.get("move_id"))
    picking = records.env["stock.picking"].browse(vals.get("picking_id"))
    return (move.picking_id | picking).filtered(
        lambda item: any(item.move_ids.mapped("wms_alternative_plan_snapshot"))
        or item.picking_type_code == "outgoing"
        and item.company_id.wms_3pl
        and item.picking_type_id.wms_alternative_approval
    )


def _alternative_create_membership(records, vals):
    """Include ORM defaults used for links without trusting other defaults."""
    defaults = records.default_get(["move_id", "picking_id", "quant_id"])
    return {**defaults, **vals}


def _check_scan_counts_stay_on_plan(lines):
    """A scanner mark cannot invent a reserved pallet on another move."""
    for move in lines.move_id:
        if not move._wms_alternative_plan_applies():
            continue
        plan = dict(move.wms_alternative_plan_snapshot or [])
        amounts = defaultdict(float)
        for line in move.move_line_ids:
            if line.state in ("done", "cancel") or not line.package_id:
                continue
            quantity = line.quantity_product_uom
            picked = line.uom_id._compute_quantity(
                line.qty_picked, move.product_id.uom_id, round=False
            )
            if (
                (move.product_id.uom_id.compare(quantity, 0) > 0
                 or move.product_id.uom_id.compare(picked, 0) > 0)
                and line.package_id.id not in plan
            ):
                raise AccessError(lines.env._(
                    "A scanned pallet must belong to this transfer's approved plan."
                ))
            amounts[line.package_id.id] += picked
        if any(
            move.product_id.uom_id.compare(amount, plan.get(package_id, 0)) > 0
            for package_id, amount in amounts.items()
        ):
            raise AccessError(lines.env._(
                "A scanned pallet exceeds this transfer's approved quantity."
            ))


def _native_effective_owner_quants(line, owner_id):
    picking = line.picking_id or line.move_id.picking_id
    if (
        not picking or not picking._wms_has_alternative_plan()
        or picking.owner_id.id != owner_id
    ):
        return line.env["stock.quant"]
    pallet = line.package_id.wms_pallet_id
    client_id = picking.owner_id.commercial_partner_id.id
    if not pallet or pallet.owner_id.commercial_partner_id.id != client_id:
        return line.env["stock.quant"]
    quants = line.package_id.quant_ids.filtered(
        lambda quant: quant.product_id == line.product_id
        and quant.location_id == line.location_id
        and (quant.quantity > 0 or quant.reserved_quantity > 0)
    )
    owners = quants._wms_known_owner_ids()
    if not quants or any(owners[quant.id] != {client_id} for quant in quants):
        return line.env["stock.quant"]
    return quants.filtered(
        lambda quant: quant.lot_id == line.lot_id
        and quant.owner_id == line.owner_id
    )


def _native_preserve_source_owner_line(line, owner_id):
    quants = _native_effective_owner_quants(line, owner_id)
    return bool(quants) and line.owner_id.id != owner_id


def _check_alternative_line_guard(records, vals=None, operation="write"):
    if _alternative_line_internal(records):
        return
    vals = vals or {}
    if operation == "write" and not records:
        return
    if operation == "write" and not _ALTERNATIVE_RESERVATION_FIELDS.intersection(vals):
        return
    if operation == "write" and has_alternative_barcode_finish_guard(records) and (
        set(vals) == {"quantity", "picked"}
        and all(
            line.uom_id.compare(vals["quantity"], line.qty_picked) == 0
            and vals["picked"] is bool(line.qty_picked)
            and (
                not line.qty_picked
                or mark_counts_on(line, line.picking_id or line.move_id.picking_id)
            )
            for line in records
        )
    ):
        return
    if operation == "write" and set(vals) == {"owner_id"}:
        if all(line.owner_id.id == vals["owner_id"] for line in records):
            return
    old = (records.picking_id | records.move_id.picking_id).filtered(
        lambda item: any(item.move_ids.mapped("wms_alternative_plan_snapshot"))
        or item.picking_type_code == "outgoing"
        and item.company_id.wms_3pl
        and item.picking_type_id.wms_alternative_approval
    )
    if old or _alternative_policy_pickings(records, vals):
        raise AccessError(records.env._(
            "A planned pallet reservation can change only through its approved proposal."
        ))


def _wms_pending_original_proposals(lines):
    proposals = lines.env["wms.alternative.pallet.proposal"]
    moves = lines.move_id.filtered(lambda move: move._wms_alternative_plan_applies())
    if not moves:
        return proposals
    origins = moves.picking_id
    for picking in moves.picking_id:
        origins |= picking._wms_backorder_parents()
    candidates = proposals.sudo().search([
        ("state", "in", ("pending", "refused")),
        "|", ("move_id", "in", moves.ids),
        ("picking_id", "in", origins.ids),
    ])
    return candidates.filtered(lambda proposal: any(
        proposal._wms_move_is_current(move.picking_id, move)
        for move in moves
    ))


def _wms_original_count_snapshot(lines):
    return {
        line.id: (
            line.move_id.id,
            line.package_id.id,
            line.uom_id._compute_quantity(
                line.qty_picked, line.product_id.uom_id, round=False
            ),
        )
        for line in lines
    }


def _wms_note_alternative_original_count(lines, before=None):
    counted = lines.filtered(
        lambda line: line.state not in ("done", "cancel")
        and line.qty_picked > 0
    )
    if not counted:
        return
    for proposal in _wms_pending_original_proposals(counted).sorted("id"):
        original_lines = counted.filtered(
            lambda line: line.package_id == proposal.original_package_id
            and proposal._wms_move_is_current(line.move_id.picking_id, line.move_id)
        )
        if not original_lines:
            continue
        if before is not None and any(
            proposal.product_id.uom_id.compare(
                line.uom_id._compute_quantity(
                    line.qty_picked, proposal.product_id.uom_id, round=False
                ),
                prior[2] if (
                    (prior := before.get(line.id))
                    and prior[:2] == (line.move_id.id, proposal.original_package_id.id)
                ) else 0,
            ) > 0
            for line in original_lines
        ):
            proposal._wms_archive_return_proof()
        proposal._wms_note_original_count()


def _wms_check_alternative_return_release(lines, vals=None, operation="write"):
    # Only the server-held scanner capability can otherwise bypass the plan
    # guard. Ordinary stock changes and the native finish/swap keep their path.
    guarded = {}
    if not _has_scan_mark_capability(lines):
        return guarded
    vals = vals or {}
    source_identity = {
        "package_id", "quant_id", "move_id", "picking_id", "product_id",
        "lot_id", "owner_id", "location_id", "uom_id",
    }
    if operation == "write" and not ({"quantity"} | source_identity) & vals.keys():
        return guarded
    for proposal in _wms_pending_original_proposals(lines):
        for line in lines:
            if (
                not proposal._wms_move_is_current(line.move_id.picking_id, line.move_id)
                or line.package_id != proposal.original_package_id
                or line.state in ("done", "cancel")
                or line.quantity_product_uom <= 0
            ):
                continue
            release = operation == "unlink" or (
                "quantity" in vals
                and line.uom_id.compare(vals["quantity"], line.quantity) < 0
            ) or any(
                name in vals and line[name].id != (vals[name] or False)
                for name in source_identity
            )
            if release:
                if "qty_picked" in vals and line.uom_id.compare(
                    vals["qty_picked"], line.qty_picked
                ) > 0:
                    raise UserError(lines.env._(
                        "Scan the returned original pallet and its reserved "
                        "position before approval or departure."
                    ))
                # A count can archive this proof on the proposal row. Lock that
                # row before reading it, as cancellation does: when the company
                # no longer serializes packages, this is the only common write
                # that makes a stale scanner release retry.
                proposal._wms_lock_return_proof()
                proposal._wms_require_return_proof()
                proposal._wms_validate_original_return_stock(move=line.move_id)
                guarded[proposal.id] = (
                    proposal, line.move_id.picking_id, line.move_id,
                )
                break
    return guarded


def _check_mark_origin_guard(records, vals):
    if (
        "wms_mark_picking_id" in vals
        and not _scan_mark_allowed(records)
        and not (
            alternative_reservation_purpose(records) == "swap"
            and not vals["wms_mark_picking_id"]
        )
    ):
        raise AccessError(
            records.env._("The transfer of a scan mark is recorded by the scan.")
        )


def _scan_mark_error(records):
    return AccessError(
        records.env._("A move line is marked scanned by the scan screen only.")
    )


def _sets_scan_mark(vals):
    return bool(vals.get("barcode_scanned")) or (
        vals.get("barcode_scan_state") == "done_forced"
    )


def _wms_issue_count_error(records, package):
    return UserError(records.env._(
        "Pallet %(pallet)s has an unresolved photo report. "
        "Prepare another planned pallet or ask the coordinator "
        "to decide its replacement.",
        pallet=package.name,
    ))


def _wms_check_issue_count(lines, vals=None):
    """A photo report prevents a successful count from every stock path."""
    vals = vals or {}
    report_model = lines.env["wms.pallet.issue.report"].sudo()
    for line in lines:
        if vals:
            raises_count = (
                "qty_picked" in vals
                and line.uom_id.compare(vals["qty_picked"], line.qty_picked) > 0
            ) or (
                vals.get("barcode_scanned") and not line.barcode_scanned
            ) or (
                vals.get("barcode_scan_state") in ("done", "done_forced")
                and line.barcode_scan_state not in ("done", "done_forced")
            )
            moves_counted = (
                (
                    "package_id" in vals
                    and vals["package_id"] != line.package_id.id
                )
                or "quant_id" in vals
                or "move_id" in vals
                or "picking_id" in vals
            ) and (line.qty_picked or _marked(line))
            if not (raises_count or moves_counted):
                continue
        elif not (line.qty_picked or _marked(line)):
            continue
        picking = line.picking_id or line.move_id.picking_id
        if vals.get("picking_id"):
            picking = lines.env["stock.picking"].browse(vals["picking_id"])
        elif vals.get("move_id"):
            picking = lines.env["stock.move"].browse(vals["move_id"]).picking_id
        if (
            not picking
            or picking.picking_type_id.code != "outgoing"
            or not picking.company_id.wms_3pl
        ):
            continue
        package = (
            lines.env["stock.package"].browse(vals["package_id"])
            if vals.get("package_id")
            else line.package_id
        )
        if vals.get("quant_id"):
            package = lines.env["stock.quant"].browse(vals["quant_id"]).package_id
        report_model._wms_serialize_packages(
            picking.move_line_ids.package_id | package
        )
        if report_model._wms_blocks_package(picking, package):
            raise _wms_issue_count_error(lines, package)
        move = line.move_id
        if vals.get("move_id"):
            move = lines.env["stock.move"].browse(vals["move_id"])
        if not move or not package:
            continue
        audit = line.wms_issue_report_id
        if audit and not report_model._wms_audit_allows_count(
            picking, move, package, audit
        ):
            raise _wms_issue_count_error(lines, package)
        ancestors = picking | picking._wms_backorder_parents()
        ancestor_reports = report_model.search([
            ("picking_id", "in", ancestors.ids),
        ])
        photo_reports = ancestor_reports.filtered(
            lambda report: report._wms_move_is_current(picking, move)
        )
        if not photo_reports and picking.backorder_id and ancestor_reports.filtered(
            lambda report: not report.request_line_id
            and report.move_id.product_id == move.product_id
        ):
            raise _wms_issue_count_error(lines, package)
        ordinary = (
            line.package_id == package and not audit and line.quantity > 0
        )
        if not photo_reports or package in photo_reports.root_package_id or (
            ordinary and package in photo_reports.other_planned_package_ids
        ):
            continue
        _report, _decision, has_issue = report_model._wms_approved_for_scan(
            picking, move, package
        )
        if has_issue and (
            line.env.context.get(_SCAN_MARK_GUARD_KEY) is not _SCAN_MARK_GUARD
            or not _report
            or (not audit and issue_root_scan_report(line) != _report)
        ):
            raise _wms_issue_count_error(lines, package)


def _wms_check_new_issue_count(model, vals_list):
    """OCA's qty_picked inverse can set a count during create via update()."""
    reports = model.env["wms.pallet.issue.report"].sudo()
    affected = False
    for vals in vals_list:
        if not (
            vals.get("qty_picked", 0) > 0
            or (vals.get("picked") and vals.get("quantity", 0) > 0)
        ):
            continue
        move = model.env["stock.move"].browse(vals.get("move_id"))
        picking = model.env["stock.picking"].browse(
            vals.get("picking_id")
        ) or move.picking_id
        package = model.env["stock.package"].browse(vals.get("package_id"))
        if (
            not picking or not package
            or picking.picking_type_id.code != "outgoing"
            or not picking.company_id.wms_3pl
        ):
            continue
        picking.check_access("read")
        reports._wms_serialize_packages(
            picking.move_line_ids.package_id | package
        )
        if reports._wms_blocks_package(picking, package):
            raise _wms_issue_count_error(model, package)
        audit = reports.browse(vals.get("wms_issue_report_id"))
        if audit and not reports._wms_audit_allows_count(
            picking, move, package, audit
        ):
            raise _wms_issue_count_error(model, package)
        ancestors = picking | picking._wms_backorder_parents()
        ancestor_reports = reports.search([
            ("picking_id", "in", ancestors.ids),
        ])
        photo_reports = ancestor_reports.filtered(
            lambda report: report._wms_move_is_current(picking, move)
        )
        if not photo_reports and picking.backorder_id and ancestor_reports.filtered(
            lambda report: not report.request_line_id
            and report.move_id.product_id == move.product_id
        ):
            raise _wms_issue_count_error(model, package)
        ordinary = move.move_line_ids.filtered(
            lambda line: line.package_id == package
            and not line.wms_issue_report_id and line.quantity > 0
        )
        if not photo_reports or package in photo_reports.root_package_id or (
            ordinary and package in photo_reports.other_planned_package_ids
        ):
            continue
        affected = True
        approval, _decision, has_issue = reports._wms_approved_for_scan(
            picking, move, package
        )
        if has_issue and (
            model.env.context.get(_SCAN_MARK_GUARD_KEY) is not _SCAN_MARK_GUARD
            or not approval
            or issue_root_scan_report(model) != approval
        ):
            raise _wms_issue_count_error(model, package)
    return affected


def _wms_check_issue_release(lines, vals=None):
    """A reported original cannot lose unpicked reservation before return."""
    triggers = {
        "quantity", "location_id", "location_dest_id", "lot_id",
        "package_id", "owner_id", "uom_id", "quant_id",
        "move_id", "picking_id",
    }
    if vals is not None and not (triggers & vals.keys()):
        return
    reports = lines.env["wms.pallet.issue.report"].sudo()
    candidates = []
    packages = lines.env["stock.package"]
    for line in lines:
        if not line.env.su and not line.env.user.has_group(
            "stock.group_stock_user"
        ):
            # The existing move-line rule gives this caller its stock error.
            continue
        picking = line.picking_id or line.move_id.picking_id
        if not picking or not line.package_id:
            continue
        remaining = line.quantity - line.qty_picked
        if line.uom_id.compare(remaining, 0) <= 0:
            continue
        if vals is not None:
            target_picking = (
                lines.env["stock.picking"].browse(vals["picking_id"])
                if vals.get("picking_id") else picking
            )
            if vals.get("move_id"):
                target_picking = lines.env["stock.move"].browse(
                    vals["move_id"]
                ).picking_id
            if (
                set(vals) <= {"move_id", "picking_id"}
                and line.env.context.get(
                    _SWAP_LOCK_BYPASS_KEY
                ) is _SWAP_LOCK_BYPASS
                and target_picking.backorder_id == picking
                and target_picking.company_id == picking.company_id
                and target_picking.wms_outbound_request_id
                == picking.wms_outbound_request_id
            ):
                continue
            releasing = (
                "quantity" in vals
                and line.uom_id.compare(vals["quantity"], line.quantity) < 0
            ) or (
                "package_id" in vals
                and vals["package_id"] != line.package_id.id
            ) or bool({
                "location_id", "location_dest_id", "lot_id", "owner_id",
                "uom_id", "quant_id",
            } & vals.keys()) or (
                "move_id" in vals and vals["move_id"] != line.move_id.id
            ) or (
                "picking_id" in vals
                and vals["picking_id"] != picking.id
            )
            if not releasing:
                continue
        reportable = (
            picking.picking_type_id.code == "outgoing"
            and picking.company_id.wms_3pl
        )
        # A report can be committed between an absence lookup and the stock
        # write. Every reportable release joins the photo/count package lock
        # before that lookup, including when no report exists yet.
        prior_report = (
            reports.browse()
            if reportable else reports._wms_latest_for_package(
                picking, line.package_id
            )
        )
        if not reportable and not prior_report and not line.wms_issue_report_id:
            continue
        packages |= picking.move_line_ids.package_id | line.package_id
        candidates.append((line, picking, reportable, prior_report))
    reports._wms_serialize_packages(packages)
    for line, picking, reportable, prior_report in candidates:
        report = (
            reports._wms_latest_for_package(
                picking, line.package_id,
                line.wms_issue_report_id.root_package_id or line.package_id,
            )
            if reportable else prior_report
        )
        prior_approval = line.wms_issue_report_id
        if not report and not prior_approval:
            continue
        reports._wms_require_all_returns_before_release(
            picking, line.package_id
        )
        reports._wms_outstanding_chain_returns(
            picking, prior_approval.root_package_id or line.package_id
        )._wms_require_return_before_release()
        if line.env.context.get(
            _ISSUE_CANCEL_RELEASE_KEY
        ) is _ISSUE_CANCEL_RELEASE or line.env.context.get(
            _ISSUE_BACKORDER_REASSIGN_KEY
        ) is _ISSUE_BACKORDER_REASSIGN:
            continue
        if report and not report.decision_ids:
            raise UserError(lines.env._(
                "Decide the pallet issue and record customer authorization "
                "before releasing its unprepared reservation."
            ))
        if not report:
            continue
        short = report._wms_issue_short_on(picking)
        if short and picking.wms_outbound_request_id and not (
            report.authorization_ids.filtered(
                lambda auth: auth.picking_id == picking
            )
        ):
            raise UserError(lines.env._(
                "Decide the pallet issue and record customer authorization "
                "before releasing its unprepared reservation."
            ))
        snapshots = line.env.cr.cache.get(_ISSUE_BACKORDER_SNAPSHOT_KEY, {})
        if picking.id not in snapshots or (short and not any(
            package_id == report.root_package_id.id
            and snapshot_report.root_package_id == report.root_package_id
            and snapshot_report._wms_move_is_current(picking, line.move_id)
            for report_id, package_id, *_rest in snapshots[picking.id]
            for snapshot_report in reports.browse(report_id)
        )):
            raise UserError(lines.env._(
                "Validate the delivery with its native backorder before "
                "releasing the reported pallet reservation."
            ))


def _marked(line):
    return line.barcode_scanned or line.barcode_scan_state == "done_forced"


def mark_counts_on(line, picking):
    """La marque de la ligne vaut un scan à la validation de ``picking``.

    Sur une sortie armée, une marque ne vaut que là où elle a été prise sous la
    règle armée (``wms_mark_picking_id``) : ce bon, ou le bon dont il est le
    reliquat d'Odoo, armé lui aussi. Une marque prise sur un bon non armé, ou
    sur un autre bon, laisse la ligne à scanner (tâche 462, qui remplace les
    gardes de déplacement des relectures 12 à 40)."""
    if not _marked(line):
        return False
    if not wms_scan_armed(picking):
        return True
    origin = line.wms_mark_picking_id
    return bool(origin) and (
        origin == picking
        or (origin == picking.backorder_id and wms_scan_armed(origin))
    )


# Ce que la marque atteste : changé hors de l'écran, elle tombe (relecture 21,
# décision du lead du 04/11/2026). ``lot_name`` devient le lot à la validation
# d'un type qui crée ses lots (relecture 36).
_MARKED_IDENTITY = ("package_id", "lot_id", "lot_name", "product_id", "uom_id")
# Où elle a été prise : la ligne qui quitte ce bon la perd, sauf vers son
# reliquat (relecture 22, décision du lead du 04/11/2026).
_MARKED_HOME = ("move_id", "picking_id")


def _pickings(line):
    # ``sudo`` to read only: the exits of the lines, for the control's
    # bookkeeping, before the move line rule (``wms_security``) has refused a
    # user without a stock role; returned in the caller's rights.
    lines = line.sudo()
    return (lines.picking_id | lines.move_id.picking_id).with_env(line.env)


def _mark_holds(line, before):
    """La marque vaut encore : ni la palette, ni le lot, ni l'article n'ont
    changé, la quantité prélevée n'a pas monté (une palette entamée ne compte
    que par « + N », décision de Rachid du 02/11/2026, relecture 23), la ligne
    reste sur un mouvement de son article, et ses bons sont ceux où elle a été
    prise ou leurs reliquats."""
    origin, identity, picked = before
    return (
        identity == tuple(line[name] for name in _MARKED_IDENTITY)
        and line.uom_id.compare(line.qty_picked, picked) <= 0
        and (not line.move_id or line.move_id.product_id == line.product_id)
        # Un reliquat armé depuis d'un bon non armé n'en est plus un pour la
        # marque, comme pour le mouvement (relectures 31 et 40).
        and all(
            picking in origin
            or (
                picking.backorder_id in origin
                and wms_scan_armed(picking) == wms_scan_armed(picking.backorder_id)
            )
            for picking in _pickings(line)
        )
    )


def unmark_lines(lines):
    """Retirer la marque, scan et « terminée » compris."""
    if lines:
        lines.write({"barcode_scanned": False, "barcode_scan_state": "pending"})


def _is_scan(vals):
    return bool(vals.get("barcode_scanned")) or (
        vals.get("barcode_scan_state") in _SCANNED_STATES
    )


# Finir sans scan, sur une sortie armée, revient au responsable du stock, noté
# au bon (décision du lead du 04/11/2026). La règle tient là où tout chemin de
# l'écran aboutit : la marque « done_forced » d'une ligne, la suppression d'une
# ligne réservée par l'écran, la clôture de la demande d'un mouvement
# (``stock_move``), quel que soit le bouton qui y mène.


def wms_scan_armed(picking):
    """Le bon sort sous le scan bloquant : sortie d'un type armé dans une
    société 3PL."""
    return bool(picking and picking._wms_exit_scan_required())


def line_note_values(line):
    return {
        "product": line.product_id.display_name,
        "lot": line.lot_id.name or "-",
        "package": line.package_id.name or "-",
        "qty": line.qty_picked,
        "uom": line.uom_id.name,
    }


def check_forced(env, trace):
    """Refuser à qui n'est pas responsable du stock ce que ``trace`` finit
    sans scan."""
    if trace and not env.su and not env.user.has_group("stock.group_stock_manager"):
        raise UserError(
            env._("Scan the pallet: only a stock manager finishes a line without a scan.")
        )


def post_forced_notes(env, trace):
    """La note au bon de chaque ligne finie sans scan : qui, quelle ligne."""
    for picking, values in trace:
        picking.message_post(
            body=env._(
                "Line finished without a scan by %(user)s: %(product)s, lot "
                "%(lot)s, pallet %(package)s, %(qty)s %(uom)s.",
                user=env.user.name,
                **values,
            ),
            subtype_xmlid="mail.mt_note",
        )


def _forced_trace(lines):
    """(bon, valeurs de la note) des lignes d'une sortie armée dont la marque
    n'y vaut pas un scan ; rien en sudo. Une marque prise hors de la règle
    armée ne dispense pas de la règle de « terminée » (tâche 462)."""
    if lines.env.su:
        return []
    return [
        (line.picking_id, line_note_values(line))
        for line in lines
        if wms_scan_armed(line.picking_id)
        and not mark_counts_on(line, line.picking_id)
    ]


class StockMoveLine(models.Model):
    """Deux règles de scan sur la ligne de mouvement.

    Une ligne de sortie partie sans sa palette ne la prend pas après coup.
    Après le déplacement des quants, Odoo 20 repasse son contrôle de colis
    entier (fin de ``stock.move.line._action_done``, puis
    ``stock.picking._check_entire_pack``) : une ligne qui a pris autant de
    cartons qu'il en reste dans la palette y est marquée « colis entier », la
    palette en destination, alors que ses cartons sont partis sans elle. La
    palette entamée, restée dans l'allée, aurait alors cette sortie pour
    dernier mouvement (type de flux de son étiquette, ``wms_package_label``),
    et ``wms_pallet`` perdrait le lot pris (tâche 105). La marque est retirée
    avant que la sortie ne soit close, donc avant que ``wms_pallet`` ne lise
    ses lignes.

    Le premier scan d'un bon est noté sur le bon au moment du scan. La ligne
    scannée peut ensuite être supprimée (déréservation, correction) : la trace
    reste sur le bon, et la modification urgente de sa demande reste refusée
    (décision du 9 octobre 2026).

    Une palette prise à la place de la palette réservée garde sur sa ligne le
    motif donné au scan, la palette remplacée, l'utilisateur et la date
    (décision du 11 octobre 2026). Ces champs ne s'écrivent que par le scan.
    """

    _inherit = "stock.move.line"

    wms_swap_reason = fields.Char(
        string="Pallet Change Reason", readonly=True, copy=False
    )
    wms_swap_replaced_package_id = fields.Many2one(
        comodel_name="stock.package",
        string="Replaced Pallet",
        readonly=True,
        copy=False,
    )
    wms_swap_user_id = fields.Many2one(
        comodel_name="res.users",
        string="Pallet Changed By",
        readonly=True,
        copy=False,
    )
    wms_swap_datetime = fields.Datetime(
        string="Pallet Changed On", readonly=True, copy=False
    )
    wms_swap_approval_state = fields.Selection(
        selection=[("pending", "To Approve"), ("approved", "Approved"), ("refused", "Refused")],
        string="Pallet Change Approval", readonly=True, copy=False, index="btree_not_null",
    )
    wms_swap_decided_by_id = fields.Many2one(
        comodel_name="res.users", string="Pallet Change Decided By", readonly=True, copy=False
    )
    wms_swap_decided_datetime = fields.Datetime(
        string="Pallet Change Decided On", readonly=True, copy=False
    )
    wms_issue_report_id = fields.Many2one(
        "wms.pallet.issue.report", readonly=True, copy=False, ondelete="restrict"
    )
    # Au rangement : la palette et l'emplacement lus par l'écran de scan. La
    # validation exige qu'ils soient encore ceux de la ligne.
    wms_scan_package_id = fields.Many2one(
        comodel_name="stock.package",
        string="Scanned Pallet",
        readonly=True,
        copy=False,
    )
    wms_scan_location_dest_id = fields.Many2one(
        comodel_name="stock.location",
        string="Scanned Destination",
        readonly=True,
        copy=False,
    )

    # Le bon où la marque a été prise sous la règle armée ; vide pour une
    # marque prise hors d'elle. Posé avec la marque, retiré avec elle.
    wms_mark_picking_id = fields.Many2one(
        comodel_name="stock.picking",
        string="Scan Mark Taken On",
        readonly=True,
        copy=False,
        index="btree_not_null",
    )

    @api.constrains("qty_picked", "package_id", "lot_id", "product_id", "uom_id")
    def _check_wms_pallet_count(self):
        """Une palette ne se compte pas au-delà de ce qu'elle contient (tâche
        536) : sur une sortie au scan bloquant, la quantité prise de toutes ses
        lignes de sortie ouvertes, quelle que soit la sortie, ne dépasse pas
        celle de ses quants, par article et par lot. La répartition d'OCA d'un
        lot de transferts ignore la sortie de la palette : sans cela, une
        palette comptée entière pour une sortie se comptait encore pour une
        autre. Une contrainte : l'écran, le formulaire, l'import et l'appel RPC
        y passent tous. Seule une ligne qui compte quelque chose peut la
        dépasser."""
        lines = self.filtered(
            lambda line: line.package_id
            and not line.uom_id.is_zero(line.qty_picked)
            and line.state not in ("done", "cancel")
            and line.picking_code == "outgoing"
            and wms_scan_armed(line.picking_id or line.move_id.picking_id)
        )
        if not lines:
            return
        # ``sudo`` : la somme porte sur toutes les lignes ouvertes de la
        # palette, que l'utilisateur les voie ou non ; lue seulement, elle ne
        # nomme que les sorties servies par cette palette.
        taken = (
            self.sudo()
            .search(
                [
                    ("package_id", "in", lines.package_id.ids),
                    ("state", "not in", ("done", "cancel")),
                    ("picking_code", "=", "outgoing"),
                ]
            )
            .filtered(lambda line: not line.uom_id.is_zero(line.qty_picked))
        )
        for package in lines.package_id.sudo():
            package_lines = taken.filtered(lambda line: line.package_id == package)
            over = package_lines._wms_pallet_over_count(package)
            if over:
                raise PalletOverCountError(
                    self._wms_pallet_over_count_message(package, package_lines, over)
                )

    @api.model_create_multi
    def create(self, vals_list):
        # Match wms_security's refusal before inspecting linked moves.
        self._wms_check_stock_user(self._wms_companies_to_create(vals_list))
        # Context defaults fill the line like vals do.
        defaults = {
            key[8:]: value for key, value in self.env.context.items()
            if key.startswith("default_")
        }
        purpose = alternative_reservation_purpose(self)
        needs_plan_guard = False
        for vals in vals_list:
            membership = _alternative_create_membership(self, vals)
            needs_plan_guard |= bool(_alternative_policy_pickings(self, membership))
            _check_alternative_line_guard(
                self, membership, operation="create"
            )
            if purpose == "swap":
                # Core otherwise inherits move.picked from a counted sibling;
                # context or personal defaults must not pre-count the new line.
                vals["picked"] = False
                vals["qty_picked"] = 0
                vals["barcode_scanned"] = False
                vals["barcode_scan_state"] = "pending"
                vals["wms_mark_picking_id"] = False
                vals.update({name: False for name in _PALLET_SWAP_FIELDS})
            _check_pallet_swap_guard(self, defaults | vals)
            _check_putaway_scan_guard(self, vals)
            _check_mark_origin_guard(self, vals)
        # Un scan ne se pose que par un utilisateur du stock : la règle
        # générale des lignes de mouvement (``wms_security``) le garantit, et
        # refuse d'abord un utilisateur sans rôle de stock.
        # Jugée sur la ligne créée, quelle que soit la source de la marque :
        # valeurs, contexte, valeur par défaut personnelle (relecture 21). Le
        # point de sauvegarde défait la création refusée, même pour un
        # appelant qui intercepterait l'erreur.
        # Preserve the native no-savepoint path when no pallet policy or scan
        # mark needs checking. A savepoint flushes pending stock computations,
        # which can be incomplete in Odoo's backorder/push pipeline.
        issue_count = _wms_check_new_issue_count(self, vals_list)
        if _scan_mark_allowed(self) and not issue_count and not needs_plan_guard:
            lines = super().create(vals_list)
        else:
            with self.env.cr.savepoint():
                lines = super().create(vals_list)
                if needs_plan_guard:
                    # Core can attach a picking-only line to a move here.
                    # Check actual membership before the savepoint commits.
                    _check_alternative_line_guard(lines, operation="create")
                    if _has_scan_mark_capability(self):
                        _check_scan_counts_stay_on_plan(lines)
                if not _scan_mark_allowed(self) and any(map(_marked, lines)):
                    raise _scan_mark_error(self)
                _wms_check_issue_count(lines)
        lines._wms_sync_mark_origin()
        lines.filtered(_marked)._wms_note_first_scan()
        _pickings(lines)._wms_clear_exit_control()
        _pickings(lines.filtered(_marked))._wms_note_exit_scanner()
        _wms_note_alternative_original_count(lines, before={})
        return lines

    def write(self, vals):
        self._wms_check_stock_user()
        count_fields = {
            "qty_picked", "picked", "quantity", "package_id", "quant_id",
            "move_id", "product_id", "uom_id",
        }
        count_before = (
            _wms_original_count_snapshot(self)
            if count_fields & vals.keys() else None
        )
        _wms_check_issue_release(self, vals)
        return_releases = _wms_check_alternative_return_release(self, vals)
        _check_swap_lock(self, vals)
        if set(vals) == {"owner_id"} and has_alternative_owner_finish_guard(self):
            # Odoo assigns the picking owner before moving its quants. Keep
            # the reserved line's exact source owner when the pallet belongs
            # to the same client, including an ownerless or contact-owned quant.
            preserved = self.filtered(
                lambda line: _native_preserve_source_owner_line(line, vals["owner_id"])
            )
            if preserved:
                remaining = self - preserved
                return remaining.write(vals) if remaining else True
        _check_alternative_line_guard(self, vals)
        _check_pallet_swap_guard(self, vals)
        _check_putaway_scan_guard(self, vals)
        _check_mark_origin_guard(self, vals)
        _wms_check_issue_count(self, vals)
        if _sets_scan_mark(vals) and not _scan_mark_allowed(self):
            # Après la règle générale des lignes (``wms_security``), qui refuse
            # d'abord un utilisateur sans rôle de stock ; le point de
            # sauvegarde défait l'écriture refusée, même pour un appelant qui
            # intercepterait l'erreur.
            with self.env.cr.savepoint():
                super().write(vals)
                raise _scan_mark_error(self)
        trace = []
        if vals.get("barcode_scan_state") == "done_forced" and not vals.get(
            "barcode_scanned"
        ):
            # « terminée » de la carte, « Forcer » de l'écran.
            trace = _forced_trace(self)
            check_forced(self.env, trace)
        marks = self._wms_marks_before(vals)
        pickings = _pickings(self)
        scan_plan_change = (
            _has_scan_mark_capability(self)
            and bool({
                "quantity", "qty_picked", "package_id", "quant_id", "picked",
                "move_id", "picking_id",
            } & vals.keys())
            and any(
                move._wms_alternative_plan_applies()
                for move in self.move_id
            )
        )
        if scan_plan_change:
            with self.env.cr.savepoint():
                result = super().write(vals)
                _check_scan_counts_stay_on_plan(self)
        else:
            result = super().write(vals)
        (pickings | _pickings(self))._wms_clear_exit_control()
        post_forced_notes(self.env, trace)
        broken = self.browse(
            line.id for line, before in marks.items() if not _mark_holds(line, before)
        )
        armed = broken.filtered(
            lambda line: any(map(wms_scan_armed, marks[line][0] | _pickings(line)))
        )
        unmark_lines(armed)
        # Hors de la règle armée, la marque reste, mais n'atteste plus ce qui a
        # été scanné : elle ne vaudra plus si le bon est armé (tâche 462).
        stale = (broken - armed).filtered("wms_mark_picking_id")
        if stale:
            with_scan_mark_guard(stale).write({"wms_mark_picking_id": False})
        if {"barcode_scanned", "barcode_scan_state"} & vals.keys():
            self._wms_sync_mark_origin(taken=_sets_scan_mark(vals))
        if _is_scan(vals):
            self._wms_note_first_scan()
        if _sets_scan_mark(vals):
            _pickings(self.filtered(_marked))._wms_note_exit_scanner()
        if count_before is not None:
            _wms_note_alternative_original_count(self, before=count_before)
        for proposal, picking, move in return_releases.values():
            proposal._wms_note_original_release(picking, move)
        return result

    def _wms_sync_mark_origin(self, taken=True):
        """Poser le bon de la marque sur les lignes qui viennent d'être
        marquées (``taken``) : leur bon s'il est armé, rien sinon ; le retirer
        des lignes qui ne sont plus marquées."""
        no_picking = self.env["stock.picking"]
        targets = {}
        for line in self:
            if not _marked(line):
                target = no_picking
            elif taken:
                target = line.picking_id if wms_scan_armed(line.picking_id) else no_picking
            else:
                continue
            if line.wms_mark_picking_id != target:
                targets[target] = targets.get(target, self.browse()) | line
        for target, lines in targets.items():
            with_scan_mark_guard(lines).write({"wms_mark_picking_id": target.id})

    def _wms_marks_before(self, vals):
        """Les lignes marquées dont l'écriture, hors de l'écran, touche ce que
        la marque atteste ou le bon où elle a été prise : leurs bons et leur
        palette, lot et article d'avant. La marque ne vaut que pour ce qui a
        été scanné, là où il l'a été."""
        # ``quant_id`` réécrit l'identité dans ``write`` du cœur
        # (``_copy_quant_info`` : article, lot, palette), seule clé à le faire
        # (relecture 28, décision du lead du 04/11/2026).
        watched = _MARKED_IDENTITY + _MARKED_HOME + ("qty_picked", "quant_id")
        if not set(watched) & vals.keys():
            return {}
        if _scan_mark_allowed(self):
            return {}
        return {
            line: (
                _pickings(line),
                tuple(line[name] for name in _MARKED_IDENTITY),
                line.qty_picked,
            )
            for line in self
            if _marked(line)
        }

    def unlink(self):
        if self.env.context.get(_MANUAL_SPLIT_KEEP_KEY) is _MANUAL_SPLIT_KEEP_CAPABILITY:
            kept_ids = set(self.env.context.get(_MANUAL_SPLIT_LINE_IDS_KEY, ()))
            if kept_ids:
                # Core `_do_unreserve` sends all unpicked lines in one unlink.
                # Preserve only the exact server-selected sealed lines; the
                # remainder follows this model's ordinary unlink guards.
                remainder = self.filtered(lambda line: line.id not in kept_ids)
                if remainder != self:
                    return remainder.unlink() if remainder else True
        self._wms_check_stock_user()
        return_releases = _wms_check_alternative_return_release(
            self, operation="unlink"
        )
        _check_alternative_line_guard(self, operation="unlink")
        # L'écran supprime les lignes d'un mouvement « en attente » (carte,
        # opérations détaillées) : une ligne réservée ou prélevée, non scannée,
        # d'une sortie armée suit la règle de « terminée ». Hors de l'écran,
        # annuler une réservation reste un geste natif.
        _wms_check_issue_release(self)
        trace = []
        if self.env.context.get(_SCAN_MARK_GUARD_KEY) is _SCAN_MARK_GUARD:
            trace = _forced_trace(
                self.filtered(lambda line: line.quantity or line.qty_picked)
            )
            check_forced(self.env, trace)
        pickings = _pickings(self)
        result = super().unlink()
        for proposal, picking, move in return_releases.values():
            proposal._wms_note_original_release(picking, move)
        post_forced_notes(self.env, trace)
        pickings._wms_clear_exit_control()
        return result

    def action_barcode_detailed_operation_unlink(self):
        # Le bouton des opérations détaillées de l'écran.
        return super(
            StockMoveLine, with_scan_mark_guard(self)
        ).action_barcode_detailed_operation_unlink()

    def _wms_note_first_scan(self):
        pickings = self.picking_id.filtered(
            lambda picking: not picking.wms_first_scan_datetime
        )
        # ``sudo`` : le scanneur n'a pas forcément l'écriture du bon ; la date
        # est posée par ce seul chemin, sous sa garde. ``skip_validation_check``
        # : un bon en cours de validation (base_tier_validation) refuse toute
        # écriture d'un champ non autorisé ; cette trace ne doit jamais faire
        # échouer le scan.
        with_first_scan_guard(pickings.sudo()).with_context(
            skip_validation_check=True
        ).write({"wms_first_scan_datetime": fields.Datetime.now()})

    def _wms_record_pallet_swap(
        self, replaced, reason, approved_proposal=False,
        issue_report=None, issue_decision=None,
    ):
        """Noter sur ces lignes la palette prise à la place de ``replaced``."""
        lines = self.with_context(**{_PALLET_SWAP_GUARD_KEY: _PALLET_SWAP_GUARD})
        vals = {
            "wms_swap_reason": reason,
            "wms_swap_replaced_package_id": replaced.id,
            "wms_swap_user_id": self.env.user.id,
            "wms_swap_datetime": fields.Datetime.now(),
        }
        # The option decides only whether an unreported new swap waits.
        # Existing photo decisions always remain attached to their scans; a
        # swap already approved through an alternative proposal waits for none.
        pending = lines.filtered(
            lambda line: issue_report or (
                not approved_proposal
                and line.picking_type_id
                and line.picking_type_id._wms_swap_approval_enforced()
            )
        )
        (lines - pending).write(vals)
        if not pending:
            return
        for line in pending:
            if issue_report:
                if (
                    not issue_report._wms_move_is_current(
                        line.picking_id or line.move_id.picking_id,
                        line.move_id,
                    )
                    or issue_decision.replacement_package_id != line.package_id
                    or issue_decision.report_id != issue_report
                ):
                    raise UserError(self.env._(
                        "The scanned pallet no longer matches its photo approval."
                    ))
                line.write(dict(
                    vals,
                    wms_swap_replaced_package_id=issue_report.planned_package_id.id,
                    wms_swap_approval_state="approved",
                    wms_swap_decided_by_id=issue_decision.user_id.id,
                    wms_swap_decided_datetime=issue_decision.decided_at,
                    wms_issue_report_id=issue_report.id,
                ))
            else:
                line.write(dict(vals, wms_swap_approval_state="pending"))
        for line in pending:
            if line.wms_issue_report_id:
                continue
            line.picking_id.message_post(body=self.env._(
                "Pallet change to approve: pallet %(pallet)s scanned instead of "
                "%(replaced)s. Reason: %(reason)s",
                pallet=line.package_id.name, replaced=replaced.name, reason=reason,
            ), subtype_xmlid="mail.mt_note")

    def action_wms_swap_approve(self):
        return self._wms_swap_decide("approved")

    def action_wms_swap_refuse(self):
        return self._wms_swap_decide("refused")

    def _wms_swap_decide(self, state):
        """Approve or refuse pending pallet changes, once; a refusal changes nothing else."""
        if not self.env.su and not self.env.user.has_group(ACCEPT_GROUP):
            raise AccessError(self.env._(
                "Only a holder of \"Loading discrepancy: accept\" decides a pallet change."
            ))
        if self - self.exists():
            raise UserError(self.env._(
                "This pallet change no longer exists: its line was removed from the exit."
            ))
        decided = self.filtered(lambda line: line.wms_swap_approval_state != "pending")
        if decided:
            raise UserError(self.env._(
                "Pallet %(pallets)s: only a pallet change to approve can be decided, once.",
                pallets=", ".join(decided.package_id.mapped("name")),
            ))
        if self.filtered("wms_issue_report_id"):
            raise UserError(self.env._(
                "This photo replacement was already decided before its scan."
            ))
        self.with_context(**{_PALLET_SWAP_GUARD_KEY: _PALLET_SWAP_GUARD}).write({
            "wms_swap_approval_state": state,
            "wms_swap_decided_by_id": self.env.user.id,
            "wms_swap_decided_datetime": fields.Datetime.now(),
        })
        for line in self:
            names = {
                "user": self.env.user.name, "pallet": line.package_id.name,
                "replaced": line.wms_swap_replaced_package_id.name,
            }
            body = self.env._(
                "Pallet change approved by %(user)s: pallet %(pallet)s instead of "
                "%(replaced)s.", **names
            ) if state == "approved" else self.env._(
                "Pallet change refused by %(user)s: pallet %(pallet)s instead of "
                "%(replaced)s. Delete its line from the detailed operations and scan "
                "the reserved pallet again.", **names
            )
            line.picking_id.message_post(body=body, subtype_xmlid="mail.mt_note")
        return True

    def _wms_pallet_over_count(self, package):
        """L'article, et le lot s'il y en a un, que ces lignes prennent de
        ``package`` au-delà de ce qu'elle en contient ; ``None`` sinon. Une
        ligne sans lot, ou d'un lot que la palette ne porte pas, compte dans le
        total de l'article."""
        picked = defaultdict(float)
        for line in self:
            qty = line.uom_id._compute_quantity(
                line.qty_picked, line.product_id.uom_id, round=False
            )
            picked[line.product_id, None] += qty
            if line.lot_id:
                picked[line.product_id, line.lot_id] += qty
        stored = defaultdict(float)
        # Le stock de la palette, lu comme l'écran le lit
        # (``_wms_stored_quants``) : ses quants non vides en emplacement
        # interne ; un quant parti chez le client avec le colis n'en est plus.
        for quant in package.quant_ids.filtered(
            lambda quant: quant.quantity > 0 and quant.location_id.usage == "internal"
        ):
            stored[quant.product_id, None] += quant.quantity
            if quant.lot_id:
                stored[quant.product_id, quant.lot_id] += quant.quantity
        # Un article ou un lot que la palette ne porte pas n'est pas compté
        # d'elle : c'est un écart, que le contrôle au chargement relève.
        for (product, lot), qty in picked.items():
            if (product, lot) in stored and product.uom_id.compare(
                qty, stored[product, lot]
            ) > 0:
                return product, lot, stored[product, lot]
        return None

    def _wms_pallet_over_count_message(self, package, package_lines, over):
        product, lot, stored = over
        # Les sorties déjà servies : celles des autres lignes de la palette ;
        # celle de la ligne écrite quand elle seule la compte trop.
        served = (package_lines - self).picking_id or package_lines.picking_id
        return self.env._(
            "Pallet %(pallet)s holds %(stored)s %(uom)s of %(product)s, already "
            "counted for %(deliveries)s: no more can be counted from it.",
            pallet=package.name,
            stored=product.uom_id.round(stored),
            uom=product.uom_id.name,
            product=(
                "%s (%s)" % (product.display_name, lot.name)
                if lot
                else product.display_name
            ),
            deliveries=", ".join(sorted(served.mapped("name"))),
        )

    def _wms_putaway_pallet(self):
        """La palette que la ligne range : à la réception, son colis de
        destination, qui n'a pas encore de stock ; au rangement interne, la
        palette qu'elle prend."""
        self.ensure_one()
        if self.picking_id.picking_type_id.code == "incoming":
            return self.result_package_id
        return self.package_id

    def _wms_scan_pending(self, picking):
        """La ligne reste à scanner : elle prend des cartons, sans scan ni
        marque « terminée » posée depuis l'écran.

        L'état de scan d'OCA 18.0 (``barcode_scan_state``) passe « fait » dès
        que la quantité prélevée couvre la réservation : une ligne cochée
        « prélevée » depuis le bureau le serait sans scan. La règle « une
        palette ne sort que scannée » lit donc ``barcode_scanned``, que seul
        l'écran pose (décision du lead du 01/11/2026).

        La marque « terminée » (``done_forced``) compte comme un scan : sur une
        sortie armée, elle ne se pose sur une ligne non scannée que pour un
        responsable du stock, validation forcée notée au bon (``write``,
        décision du lead du 04/11/2026, qui revient sur celle du 01/11).

        La quantité jugée est celle que la ligne fera sortir
        (``_wms_loaded_qty``) : une ligne sans réservation dont la prise est
        posée au bureau sort elle aussi, ``stock_move_line_qty_picked``
        recopiant la prise dans la quantité à la validation.

        La marque est jugée à la validation de ``picking`` : sur une sortie
        armée, elle ne vaut que prise sur ce bon ou sur celui dont il est le
        reliquat (``mark_counts_on``)."""
        self.ensure_one()
        return self.uom_id.compare(self._wms_loaded_qty(), 0) > 0 and not (
            mark_counts_on(self, picking)
        )

    def _wms_loaded_qty(self):
        """La quantité que la ligne fait sortir, dans son unité : la prise
        comptée (``qty_picked``) d'une ligne prélevée, la réservation d'une
        ligne que personne n'a prélevée, comme la validation d'Odoo."""
        self.ensure_one()
        return self.qty_picked if self.picked else self.quantity

    def _wms_record_putaway_scan(self, package, location):
        """Noter sur ces lignes la palette et l'emplacement lus au rangement."""
        self.with_context(**{_PUTAWAY_SCAN_GUARD_KEY: _PUTAWAY_SCAN_GUARD}).write(
            {
                "wms_scan_package_id": package.id,
                "wms_scan_location_dest_id": location.id,
            }
        )

    def _action_done(self):
        loose = self.filtered(
            lambda line: line.picking_code == "outgoing"
            and line.company_id.wms_3pl
            and line.package_id
            and not line.result_package_id
        )
        res = super()._action_done()
        remarked = loose.exists().filtered(
            lambda line: line.result_package_id == line.package_id
        )
        if remarked:
            remarked.write({"result_package_id": False, "is_entire_pack": False})
        return res
