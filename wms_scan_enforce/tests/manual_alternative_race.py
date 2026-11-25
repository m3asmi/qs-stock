# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Run manually on a dedicated disposable, committed Odoo 20 database.

From ``odoo-bin shell -d <disposable>``::

    from odoo.addons.wms_scan_enforce.tests.manual_alternative_race import run
    run(env)

The regular TransactionCase fixture is uncommitted and cannot prove a race
between independent PostgreSQL repeatable-read transactions.
"""

import base64
import logging
import threading
import time
from datetime import date, timedelta
from io import BytesIO

from PIL import Image

from odoo import api, fields
from odoo.exceptions import UserError
from odoo.fields import Command

from odoo.addons.wms_picking_strategy.models.stock_quant import RESERVE_PACKAGE_KEY
from odoo.addons.wms_scan_enforce.models.stock_move_line import with_scan_mark_guard


_logger = logging.getLogger(__name__)


def _fixture(env):
    company = env.ref("base.main_company")
    company.wms_3pl = True
    stock = env.ref("stock.stock_location_stock")
    customer = env.ref("stock.stock_location_customers")
    operation = env.ref("stock.picking_type_out")
    operation.wms_scan_required = True
    operation.wms_alternative_approval = True
    shelf = env["stock.location"].create({
        "name": "Race alternative 565", "usage": "internal", "location_id": stock.id,
    })
    owner = env["res.partner"].create({"name": "Race owner 565"})
    category = env["wms.zone.category"].create({
        "name": "Race category 565", "code": "RACE565",
    })
    dimension = env.ref("wms_pallet.pallet_dimension_euro")
    coordinator = env["res.users"].create({
        "name": "Race coordinator 565", "login": "race.coordinator.565",
        "group_ids": [Command.set([
            env.ref("wms_scan_enforce.group_loading_discrepancy_accept").id,
            env.ref("stock.group_stock_user").id,
        ])],
    })
    operator = env["res.users"].create({
        "name": "Race return operator 567", "login": "race.return.operator.567",
        "group_ids": [Command.set([
            env.ref("wms_security.group_cariste").id,
            env.ref("stock.group_tracking_lot").id,
            env.ref("stock.group_production_lot").id,
        ])],
    })
    image = BytesIO()
    Image.new("RGB", (2, 2), "red").save(image, format="PNG")
    photo = base64.b64encode(image.getvalue()).decode()

    def product(name):
        return env["product.product"].create({
            "name": name, "default_code": name, "is_storable": True,
            "wms_zone_category_id": category.id,
        })

    def pallet(item, name):
        package = env["stock.package"].create({"name": name})
        env["stock.quant"].create({
            "product_id": item.id, "location_id": shelf.id,
            "quantity": 30, "package_id": package.id, "owner_id": owner.id,
        })
        record = env["wms.pallet"].create({
            "owner_id": owner.id, "product_id": item.id,
            "sanitary_category_id": category.id, "carton_qty": 30,
            "dimension_id": dimension.id, "package_id": package.id,
            "lot_line_ids": [Command.create({
                "carton_qty": 30, "expiry_date": date(2027, 5, 1),
            })],
        })
        record.state = "stored"
        return record

    def picking(item, imposed=None, assign=True):
        move_vals = {
            "product_id": item.id, "product_uom_qty": 30,
            "uom_id": item.uom_id.id, "location_id": stock.id,
            "location_dest_id": customer.id,
        }
        if imposed:
            move_vals["wms_restrict_pallet_id"] = imposed.id
        record = env["stock.picking"].create({
            "picking_type_id": operation.id, "location_id": stock.id,
            "location_dest_id": customer.id, "partner_id": owner.id,
            "owner_id": owner.id, "move_ids": [Command.create(move_vals)],
        })
        if assign:
            record.action_confirm()
            record.action_assign()
        return record

    def proposal(record, original, candidate):
        screen = env["wiz.stock.barcodes.read.picking"].create({
            "picking_id": record.id, "package_id": candidate.package_id.id,
            "wms_alternative_photo": photo,
            "wms_swap_reason": "Race fixture: original inaccessible",
        })
        result = env["wms.alternative.pallet.proposal"]._wms_create_from_scan(
            screen, original.package_id, record.move_ids,
        )
        result._wms_validate_current()
        result.with_user(operator)._wms_declare_physical_move("never_moved")
        return result

    return product, pallet, picking, proposal, coordinator


def _run_race(env, proposal_id, competing, native=False):
    registry = env.registry
    company_id = env.company.id
    coordinator_id = env["res.users"].search([
        ("login", "=", "race.coordinator.565"),
    ], limit=1).id
    snapshot_ready = threading.Event()
    first_holding = threading.Event()
    begin_second = threading.Event()
    release_first = threading.Event()
    second_attempting = threading.Event()
    outcomes = {}

    def coordinator_env(cursor):
        return api.Environment(cursor, coordinator_id, {
            "allowed_company_ids": [company_id],
        })

    def first():
        try:
            with registry.cursor() as cursor:
                local = coordinator_env(cursor)
                local["wms.alternative.pallet.proposal"].browse(
                    proposal_id
                ).action_approve()
                first_holding.set()
                if not release_first.wait(10):
                    raise AssertionError("first transaction was never released")
                cursor.commit()
                outcomes["first"] = "approved"
        except Exception as error:  # assertion reports the exact concurrent failure
            outcomes["first"] = error
            first_holding.set()

    def second():
        try:
            with registry.cursor() as cursor:
                local = coordinator_env(cursor)
                cursor.execute("SELECT pg_backend_pid()")
                outcomes["second_pid"] = cursor.fetchone()[0]
                # This first read fixes a snapshot before the other approval.
                cursor.execute("SELECT state FROM stock_picking WHERE id = %s", [
                    competing.id if native else competing.picking_id.id,
                ])
                snapshot_ready.set()
                if not begin_second.wait(10):
                    raise AssertionError("second transaction was never released")
                second_attempting.set()
                if native:
                    local["stock.picking"].browse(competing.id).action_assign()
                else:
                    local["wms.alternative.pallet.proposal"].browse(
                        competing.id
                    ).action_approve()
                cursor.commit()
                outcomes["second"] = "committed"
        except Exception as error:  # SQLSTATE is checked below
            outcomes["second"] = getattr(error, "pgcode", None) or error
            snapshot_ready.set()
            second_attempting.set()

    second_thread = threading.Thread(target=second, name="race-second")
    first_thread = threading.Thread(target=first, name="race-first")
    second_thread.start()
    assert snapshot_ready.wait(10), "second snapshot did not start"
    first_thread.start()
    assert first_holding.wait(10), "first approval did not finish"
    assert outcomes.get("first") is None, outcomes.get("first")
    begin_second.set()
    assert second_attempting.wait(10), "second contender did not start"
    deadline = time.monotonic() + 5
    blocked = False
    while time.monotonic() < deadline:
        with registry.cursor() as cursor:
            cursor.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                [outcomes["second_pid"]],
            )
            row = cursor.fetchone()
            blocked = bool(row and row[0] == "Lock")
        if blocked or "second" in outcomes:
            break
        time.sleep(0.05)
    release_first.set()
    first_thread.join(10)
    second_thread.join(10)
    assert not first_thread.is_alive() and not second_thread.is_alive()
    assert outcomes["first"] == "approved", outcomes
    assert outcomes.get("second") in ("40001", "55P03"), outcomes
    if not native:
        assert blocked, "second approval did not wait for the package mutex"
    return outcomes


def _assert_package(env, package, approved, pending=None):
    with env.registry.cursor() as cursor:
        local = api.Environment(cursor, env.uid, dict(env.context))
        quants = local["stock.quant"].sudo().search([
            ("package_id", "=", package.id),
        ])
        assert sum(quants.mapped("quantity")) == 30
        assert sum(quants.mapped("reserved_quantity")) == 30
        assert not quants.filtered(
            lambda quant: not quant.quantity and quant.reserved_quantity
        ), "a hidden zero-stock quant carries a reservation"
        dimensions = {}
        for quant in quants:
            key = (
                quant.product_id.id, quant.lot_id.id, quant.owner_id.id,
                quant.location_id.id, quant.package_id.id,
            )
            physical, reserved_qty = dimensions.get(key, (0, 0))
            dimensions[key] = (
                physical + quant.quantity,
                reserved_qty + quant.reserved_quantity,
            )
        assert all(
            reserved_qty <= physical for physical, reserved_qty in dimensions.values()
        ), "reservation exceeds physical stock in a product/lot/owner/location/package"
        proposals = local["wms.alternative.pallet.proposal"]
        assert proposals.browse(approved.id).state == "approved"
        if pending:
            assert proposals.browse(pending.id).state == "pending"


def _run_metadata_race(env, proposal_id, pallet_id, quant_id=None, lot_id=None):
    """A committed eligibility edit makes a stale approval retry and refuse."""
    registry = env.registry
    company_id = env.company.id
    coordinator_id = env["res.users"].search([
        ("login", "=", "race.coordinator.565"),
    ], limit=1).id
    snapshot_ready = threading.Event()
    metadata_holding = threading.Event()
    begin_approval = threading.Event()
    release_metadata = threading.Event()
    approval_attempting = threading.Event()
    outcomes = {}

    def mutate_metadata():
        try:
            with registry.cursor() as cursor:
                local = api.Environment(cursor, env.uid, dict(env.context))
                if quant_id:
                    local["stock.quant"].browse(quant_id).write({"lot_id": lot_id})
                else:
                    local["wms.pallet"].browse(pallet_id)._wms_set_quarantined()
                metadata_holding.set()
                if not release_metadata.wait(10):
                    raise AssertionError("quarantine was never released")
                cursor.commit()
                outcomes["metadata"] = "committed"
        except Exception as error:
            outcomes["metadata"] = error
            metadata_holding.set()

    def approve():
        try:
            with registry.cursor() as cursor:
                local = api.Environment(cursor, coordinator_id, {
                    "allowed_company_ids": [company_id],
                })
                cursor.execute("SELECT pg_backend_pid()")
                outcomes["approval_pid"] = cursor.fetchone()[0]
                cursor.execute(
                    "SELECT state FROM stock_picking WHERE id = "
                    "(SELECT picking_id FROM wms_alternative_pallet_proposal WHERE id = %s)",
                    [proposal_id],
                )
                snapshot_ready.set()
                if not begin_approval.wait(10):
                    raise AssertionError("approval was never started")
                approval_attempting.set()
                local["wms.alternative.pallet.proposal"].browse(
                    proposal_id
                ).action_approve()
                cursor.commit()
                outcomes["approval"] = "committed"
        except Exception as error:
            outcomes["approval"] = getattr(error, "pgcode", None) or error
            snapshot_ready.set()
            approval_attempting.set()

    second_thread = threading.Thread(target=approve, name="metadata-race-approval")
    first_thread = threading.Thread(target=mutate_metadata, name="metadata-race-edit")
    second_thread.start()
    assert snapshot_ready.wait(10), "approval snapshot did not start"
    first_thread.start()
    assert metadata_holding.wait(10), "quarantine did not complete"
    assert outcomes.get("metadata") is None, outcomes.get("metadata")
    begin_approval.set()
    assert approval_attempting.wait(10), "approval did not start"
    deadline = time.monotonic() + 5
    blocked = False
    while time.monotonic() < deadline:
        with registry.cursor() as cursor:
            cursor.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s",
                [outcomes["approval_pid"]],
            )
            row = cursor.fetchone()
            blocked = bool(row and row[0] == "Lock")
        if blocked or "approval" in outcomes:
            break
        time.sleep(0.05)
    release_metadata.set()
    first_thread.join(10)
    second_thread.join(10)
    assert not first_thread.is_alive() and not second_thread.is_alive()
    assert outcomes["metadata"] == "committed", outcomes
    assert blocked, "approval did not wait for a metadata package lock"
    assert outcomes.get("approval") in ("40001", "55P03"), outcomes
    with registry.cursor() as cursor:
        local = api.Environment(cursor, env.uid, dict(env.context))
        if quant_id:
            assert local["stock.quant"].browse(quant_id).lot_id.id == lot_id
        else:
            assert local["wms.pallet"].browse(pallet_id).wms_quarantined
        assert local["wms.alternative.pallet.proposal"].browse(
            proposal_id
        ).state == "pending"
        try:
            local["wms.alternative.pallet.proposal"].browse(
                proposal_id
            ).with_user(coordinator_id).action_approve()
        except UserError:
            cursor.rollback()
        else:
            raise AssertionError("retry approved a changed pallet")
    return outcomes


def run_count_proof_race(env):
    """A count on an old snapshot must retry after a committed return scan.

    Run alone on a fresh task624_alt_return_race_* disposable database. The
    fixture is committed so the two cursors see the same physical reservation.
    """
    if not env.cr.dbname.startswith("task624_alt_return_race_"):
        raise AssertionError("run only on an owned disposable task624 race DB")
    product, pallet, picking, proposal, _coordinator = _fixture(env)
    item = product("RACE624-COUNT")
    pallets = [
        pallet(item, "RACE624-A"), pallet(item, "RACE624-B"),
    ]
    transfer = picking(item)
    original = next(
        record for record in pallets
        if record.package_id == transfer.move_line_ids.package_id
    )
    candidate = next(record for record in pallets if record != original)
    replacement = proposal(transfer, original, candidate)
    # The earlier declaration is immutable; counting must have begun before
    # the return scan, so a second count tests proof freshness.
    line = transfer.move_line_ids
    line.write({"qty_picked": 1})
    assert replacement.original_count_started
    replacement.original_location_id.barcode = "RACE624-RETURN-SLOT"
    env.cr.commit()

    registry = env.registry
    with registry.cursor() as stale_cursor:
        stale = api.Environment(stale_cursor, env.uid, dict(env.context))
        stale_cursor.execute(
            "SELECT qty_picked FROM stock_move_line WHERE id = %s", [line.id]
        )
        assert stale_cursor.fetchone()[0] == 1
        with registry.cursor() as proof_cursor:
            proof = api.Environment(proof_cursor, env.uid, dict(env.context))
            active = proof["wms.alternative.pallet.proposal"].browse(replacement.id)
            active.with_user(proof["res.users"].search([
                ("login", "=", "race.return.operator.567"),
            ], limit=1))._wms_record_return_scan(
                original.package_id.name, "RACE624-RETURN-SLOT",
            )
            proof_cursor.commit()
        try:
            stale["stock.move.line"].browse(line.id).write({"qty_picked": 2})
            stale_cursor.commit()
        except Exception as error:
            assert getattr(error, "pgcode", None) == "40001", error
            stale_cursor.rollback()
        else:
            raise AssertionError("stale count committed after a newer return scan")

    with registry.cursor() as retry_cursor:
        retry = api.Environment(retry_cursor, env.uid, dict(env.context))
        current = retry["wms.alternative.pallet.proposal"].browse(replacement.id)
        assert current.return_proved_datetime
        assert retry["stock.move.line"].browse(line.id).qty_picked == 1
        retry["stock.move.line"].browse(line.id).write({"qty_picked": 2})
        assert not current.return_proved_datetime
        assert len(current.return_proof_history) == 1
        retry_cursor.commit()
    return "stale count retried; fresh count archived the proof"


def run_cancel_count_race(env):
    """A cancellation snapshot must retry after a count archives its proof.

    Run alone on a fresh task624_alt_return_race_* disposable database. The
    manual split leaves one carton on the parent and 29 on its descendant,
    both reserving the same original pallet and sharing the recorded return.
    """
    if not env.cr.dbname.startswith("task624_alt_return_race_"):
        raise AssertionError("run only on an owned task624 race DB")
    product, pallet, picking, proposal, _coordinator = _fixture(env)
    item = product("RACE624-CANCEL")
    pallets = [
        pallet(item, "RACE624-CANCEL-A"), pallet(item, "RACE624-CANCEL-B"),
    ]
    parent = picking(item)
    original = next(
        record for record in pallets
        if record.package_id == parent.move_line_ids.package_id
    )
    candidate = next(record for record in pallets if record != original)
    replacement = proposal(parent, original, candidate)
    replacement.original_location_id.barcode = "RACE624-CANCEL-SLOT"
    operator = env["res.users"].search([
        ("login", "=", "race.return.operator.567"),
    ], limit=1)
    action = parent.with_user(operator).action_barcode_scan()
    screen = env["wiz.stock.barcodes.read.picking"].with_user(operator).browse(
        action["res_id"]
    )
    screen.product_id = item
    screen.location_id = original.package_id.quant_ids.location_id
    screen.barcode = original.package_id.name
    assert screen.process_barcode_package_id()
    screen.product_qty = 1
    assert screen.action_confirm(), screen.message
    replacement.with_user(operator)._wms_record_return_scan(
        original.package_id.name, "RACE624-CANCEL-SLOT",
    )
    assert replacement.return_proved_datetime
    parent_line = parent.move_line_ids.filtered(
        lambda line: line.package_id == original.package_id
    )
    assert len(parent_line) == 1
    screen.todo_line_ids.filtered(
        lambda todo: parent_line in todo.line_ids
    ).action_todo_next()
    parent.action_split_transfer()
    descendant = parent.backorder_ids
    assert len(descendant) == 1
    descendant_line = descendant.move_line_ids.filtered(
        lambda line: line.package_id == original.package_id
    )
    assert len(descendant_line) == 1
    assert replacement.return_proved_datetime
    env.cr.commit()

    registry = env.registry
    with registry.cursor() as stale_cursor:
        stale = api.Environment(stale_cursor, env.uid, dict(env.context))
        # Reading the proof fixes a repeatable-read snapshot before the count.
        stale_cursor.execute(
            "SELECT return_proved_datetime FROM wms_alternative_pallet_proposal "
            "WHERE id = %s", [replacement.id],
        )
        assert stale_cursor.fetchone()[0]
        with registry.cursor() as count_cursor:
            count = api.Environment(count_cursor, env.uid, dict(env.context))
            # The '+ N' count reaches this same archival primitive after
            # changing its own line. Calling it directly isolates the proposal
            # row, the sole mandatory conflict point available to cancellation.
            assert descendant_line.qty_picked == 0
            count["wms.alternative.pallet.proposal"].browse(
                replacement.id
            )._wms_archive_return_proof()
            current = count["wms.alternative.pallet.proposal"].browse(
                replacement.id
            )
            assert not current.return_proved_datetime
            count_cursor.commit()
        try:
            stale["stock.picking"].browse(parent.id).action_cancel()
            stale_cursor.commit()
        except Exception as error:
            assert getattr(error, "pgcode", None) == "40001", error
            stale_cursor.rollback()
        else:
            raise AssertionError("stale cancellation used a count-invalidated proof")

    with registry.cursor() as retry_cursor:
        retry = api.Environment(retry_cursor, env.uid, dict(env.context))
        current = retry["wms.alternative.pallet.proposal"].browse(replacement.id)
        assert not current.return_proved_datetime
        try:
            retry["stock.picking"].browse(parent.id).action_cancel()
        except UserError as error:
            assert "Scan the returned original pallet" in str(error), error
        else:
            raise AssertionError("fresh cancellation accepted an invalidated proof")
        assert retry["stock.picking"].browse(parent.id).state != "cancel"
        reserved = sum(retry["stock.quant"].search([
            ("package_id", "=", original.package_id.id),
        ]).mapped("reserved_quantity"))
        assert reserved == 30, reserved
        retry_cursor.rollback()
    return "stale cancellation retried; fresh cancellation kept the reservation"


def run_release_count_race(env):
    """A scanner release must conflict with a concurrent count's proof archival.

    Run alone on a fresh task624_alt_return_race_* disposable database. The
    manual split leaves the parent and the descendant reserving the original
    pallet, with a proof already consumed on this parent. After the company
    leaves 3PL mode, the old parent card must not reduce its reservation from a
    snapshot in which a newer descendant count has not yet archived the proof.
    """
    if not env.cr.dbname.startswith("task624_alt_return_race_"):
        raise AssertionError("run only on an owned task624 race DB")
    product, pallet, picking, proposal, _coordinator = _fixture(env)
    item = product("RACE624-RELEASE")
    pallets = [
        pallet(item, "RACE624-RELEASE-A"), pallet(item, "RACE624-RELEASE-B"),
    ]
    parent = picking(item)
    original = next(
        record for record in pallets
        if record.package_id == parent.move_line_ids.package_id
    )
    candidate = next(record for record in pallets if record != original)
    replacement = proposal(parent, original, candidate)
    replacement.original_location_id.barcode = "RACE624-RELEASE-SLOT"
    operator = env["res.users"].search([
        ("login", "=", "race.return.operator.567"),
    ], limit=1)
    action = parent.with_user(operator).action_barcode_scan()
    screen = env["wiz.stock.barcodes.read.picking"].with_user(operator).browse(
        action["res_id"]
    )
    screen.product_id = item
    screen.location_id = original.package_id.quant_ids.location_id
    screen.barcode = original.package_id.name
    assert screen.process_barcode_package_id(), screen.message
    screen.product_qty = 2
    assert screen.action_confirm(), screen.message
    replacement.with_user(operator)._wms_record_return_scan(
        original.package_id.name, "RACE624-RELEASE-SLOT",
    )
    assert replacement.return_proved_datetime
    parent_line = parent.move_line_ids.filtered(
        lambda line: line.package_id == original.package_id
    )
    assert len(parent_line) == 1
    assert parent_line.qty_picked == 2
    screen.todo_line_ids.filtered(
        lambda todo: parent_line in todo.line_ids
    ).action_todo_next()
    assert parent_line.quantity == 2
    assert replacement.original_reservation_released
    assert len(replacement.return_proof_history) == 1
    parent.action_split_transfer()
    descendant = parent.backorder_ids
    assert len(descendant) == 1
    descendant_line = descendant.move_line_ids.filtered(
        lambda line: line.package_id == original.package_id
    )
    assert len(descendant_line) == 1
    # Correct the parent down to one carton while keeping its reservation and
    # the proof recorded for this very picking/generation.
    with_scan_mark_guard(parent_line).write({"qty_picked": 1})
    assert parent_line.qty_picked == 1
    assert parent_line.quantity == 2
    assert replacement.return_proved_datetime
    env.company.wms_3pl = False
    env.cr.commit()

    registry = env.registry
    with registry.cursor() as stale_cursor:
        stale = api.Environment(stale_cursor, env.uid, dict(env.context))
        # Reading the proof fixes a repeatable-read snapshot before the count.
        stale_cursor.execute(
            "SELECT return_proved_datetime FROM wms_alternative_pallet_proposal "
            "WHERE id = %s", [replacement.id],
        )
        assert stale_cursor.fetchone()[0]
        with registry.cursor() as count_cursor:
            count = api.Environment(count_cursor, env.uid, dict(env.context))
            # The '+ N' count of the same pallet archives this proof on the
            # proposal row after changing its own reserved line.
            count_line = count["stock.move.line"].browse(descendant_line.id)
            assert count_line.qty_picked == 0
            with_scan_mark_guard(count_line).write({"qty_picked": 1})
            current = count["wms.alternative.pallet.proposal"].browse(
                replacement.id
            )
            assert not current.return_proved_datetime
            assert len(current.return_proof_history) == 2
            count_cursor.commit()
        try:
            # Card finishing reduces the parent's reserved quantity under its
            # old snapshot; the proof it consumes is gone in committed state.
            stale_line = stale["stock.move.line"].browse(parent_line.id)
            with_scan_mark_guard(stale_line).write({"quantity": 1})
            stale_cursor.commit()
        except Exception as error:
            assert getattr(error, "pgcode", None) == "40001", error
            stale_cursor.rollback()
        else:
            raise AssertionError("stale scanner release used invalidated proof")

    with registry.cursor() as retry_cursor:
        retry = api.Environment(retry_cursor, env.uid, dict(env.context))
        current = retry["wms.alternative.pallet.proposal"].browse(replacement.id)
        assert not current.return_proved_datetime
        retry_line = retry["stock.move.line"].browse(parent_line.id)
        assert retry_line.quantity == 2, retry_line.quantity
        try:
            with_scan_mark_guard(retry_line).write({"quantity": 1})
        except UserError as error:
            assert "Scan the returned original pallet" in str(error), error
            retry_cursor.rollback()
        else:
            raise AssertionError("fresh scanner release accepted invalid proof")
        reserved = sum(retry["stock.quant"].search([
            ("package_id", "=", original.package_id.id),
        ]).mapped("reserved_quantity"))
        assert reserved == 30, reserved
    return "stale release retried; fresh release demanded a return scan"


def _completion_call(picking, finish):
    if finish == "button_validate":
        return picking.button_validate()
    if finish == "_action_done":
        return picking._action_done()
    raise AssertionError("unknown completion entry point: %s" % finish)


def run_completion_count_race(env, finish="button_validate"):
    """Native completion must conflict with a count archiving its return proof.

    Run alone on a fresh task624_alt_return_race_* disposable database. A sealed
    manual split leaves two cartons on the parent and 28 on the descendant, both
    on the original pallet. The parent's proof was consumed by the split; after
    3PL is disabled, a descendant '+ N' count archives it on the proposal row.
    Completion has no scanner-card guard there, so the proposal row is the only
    common conflict point that can force the stale validation to retry. ``finish``
    exercises both callers of ``_wms_check_alternative_return_proof``.
    """
    if not env.cr.dbname.startswith("task624_alt_return_race_"):
        raise AssertionError("run only on an owned task624 race DB")
    product, pallet, picking, proposal, _coordinator = _fixture(env)
    item = product("RACE624-COMPLETION")
    pallets = [
        pallet(item, "RACE624-COMPLETION-A"),
        pallet(item, "RACE624-COMPLETION-B"),
    ]
    parent = picking(item)
    original = next(
        record for record in pallets
        if record.package_id == parent.move_line_ids.package_id
    )
    candidate = next(record for record in pallets if record != original)
    replacement = proposal(parent, original, candidate)
    replacement.original_location_id.barcode = "RACE624-COMPLETION-SLOT"
    operator = env["res.users"].search([
        ("login", "=", "race.return.operator.567"),
    ], limit=1)
    action = parent.with_user(operator).action_barcode_scan()
    screen = env["wiz.stock.barcodes.read.picking"].with_user(operator).browse(
        action["res_id"]
    )
    screen.product_id = item
    screen.location_id = original.package_id.quant_ids.location_id
    screen.barcode = original.package_id.name
    assert screen.process_barcode_package_id(), screen.message
    screen.product_qty = 2
    assert screen.action_confirm(), screen.message
    replacement.with_user(operator)._wms_record_return_scan(
        original.package_id.name, "RACE624-COMPLETION-SLOT",
    )
    assert replacement.return_proved_datetime
    parent_line = parent.move_line_ids.filtered(
        lambda line: line.package_id == original.package_id
    )
    assert len(parent_line) == 1
    screen.todo_line_ids.filtered(
        lambda todo: parent_line in todo.line_ids
    ).action_todo_next()
    assert parent_line.quantity == 2
    assert replacement.original_reservation_released
    assert len(replacement.return_proof_history) == 1
    parent.action_split_transfer()
    descendant = parent.backorder_ids
    assert len(descendant) == 1
    descendant_line = descendant.move_line_ids.filtered(
        lambda line: line.package_id == original.package_id
    )
    assert len(descendant_line) == 1
    # The parent leaves two cartons reserved but only one counted; its proof
    # belongs to this picking and generation, not to the descendant's count.
    with_scan_mark_guard(parent_line).write({"qty_picked": 1})
    assert parent_line.qty_picked == 1
    assert parent_line.quantity == 2
    assert replacement.return_proved_datetime
    env.company.wms_3pl = False
    env.cr.commit()

    registry = env.registry
    with registry.cursor() as stale_cursor:
        stale = api.Environment(stale_cursor, env.uid, dict(env.context))
        # Reading the proof fixes a repeatable-read snapshot before the count.
        stale_cursor.execute(
            "SELECT return_proved_datetime FROM wms_alternative_pallet_proposal "
            "WHERE id = %s", [replacement.id],
        )
        assert stale_cursor.fetchone()[0]
        with registry.cursor() as count_cursor:
            count = api.Environment(count_cursor, env.uid, dict(env.context))
            count_line = count["stock.move.line"].browse(descendant_line.id)
            assert count_line.qty_picked == 0
            with_scan_mark_guard(count_line).write({"qty_picked": 1})
            current = count["wms.alternative.pallet.proposal"].browse(
                replacement.id
            )
            assert not current.return_proved_datetime
            assert len(current.return_proof_history) == 2
            count_cursor.commit()
        try:
            # Native completion writes the line quantity without the scanner
            # card's release guard; it must still retry on the proposal row.
            _completion_call(stale["stock.picking"].browse(parent.id), finish)
            stale_cursor.commit()
        except Exception as error:
            assert getattr(error, "pgcode", None) == "40001", error
            stale_cursor.rollback()
        else:
            raise AssertionError("stale completion used a count-invalidated proof")

    with registry.cursor() as retry_cursor:
        retry = api.Environment(retry_cursor, env.uid, dict(env.context))
        current = retry["wms.alternative.pallet.proposal"].browse(replacement.id)
        assert not current.return_proved_datetime
        retry_line = retry["stock.move.line"].browse(parent_line.id)
        assert retry_line.quantity == 2, retry_line.quantity
        reserved = sum(retry["stock.quant"].search([
            ("package_id", "=", original.package_id.id),
        ]).mapped("reserved_quantity"))
        assert reserved == 30, reserved
        try:
            _completion_call(retry["stock.picking"].browse(parent.id), finish)
        except UserError as error:
            assert "Scan the returned original pallet" in str(error), error
            retry_cursor.rollback()
        else:
            raise AssertionError("fresh completion accepted an invalidated proof")
        assert sum(retry["stock.quant"].search([
            ("package_id", "=", original.package_id.id),
        ]).mapped("reserved_quantity")) == 30
    return "%s: stale completion retried; fresh demanded a return scan" % finish


def run_completion_count_race_action_done(env):
    """Same invariant through the server-side ``_action_done`` caller."""
    return run_completion_count_race(env, finish="_action_done")


def run_split_release_chain(env, fixture=None):
    """A proved source cancellation must release its remainder's snapshot.

    Reviewer scenario: 40 demanded, 30 reserved on the original pallet and 10
    unreserved; the source is cancelled after proof, the remainder is reserved
    and 20 cartons leave on another transfer before the remainder is cancelled.
    """
    if not env.cr.dbname.startswith("task565_alt_race_"):
        raise AssertionError("run only on an owned task565_alt_race_* disposable DB")
    product, pallet, _picking, proposal, _coordinator = fixture or _fixture(env)
    operation = env.ref("stock.picking_type_out")
    previous_method = operation.reservation_method
    previous_days = operation.reservation_days_before
    operation.reservation_method = "manual"
    operation.reservation_days_before = 0
    item = product("RACE624-SPLIT-RELEASE")
    source_pallet = pallet(item, "RACE624-SPLIT-A")
    original = source_pallet.package_id
    source = env["stock.picking"].create({
        "picking_type_id": operation.id,
        "scheduled_date": fields.Datetime.now() + timedelta(days=30),
        "location_id": env.ref("stock.stock_location_stock").id,
        "location_dest_id": env.ref("stock.stock_location_customers").id,
        "partner_id": source_pallet.owner_id.id,
        "owner_id": source_pallet.owner_id.id,
        "move_ids": [Command.create({
            "product_id": item.id, "product_uom_qty": 40,
            "uom_id": item.uom_id.id,
            "location_id": env.ref("stock.stock_location_stock").id,
            "location_dest_id": env.ref("stock.stock_location_customers").id,
        })],
    })
    source.action_confirm()
    source.action_assign()
    assert sum(original.quant_ids.mapped("reserved_quantity")) == 30
    candidate = pallet(item, "RACE624-SPLIT-B")
    replacement = proposal(source, source_pallet, candidate)
    assert replacement.return_declared_datetime
    source.action_split_transfer()
    remainder = source.backorder_ids
    assert len(remainder) == 1
    assert remainder.move_ids.product_uom_qty == 10
    assert sum(original.quant_ids.mapped("reserved_quantity")) == 30
    source.action_cancel()
    assert source.state == "cancel"
    assert not sum(original.quant_ids.mapped("reserved_quantity"))
    assert replacement.original_reservation_released
    remainder.move_ids.with_context(
        **{RESERVE_PACKAGE_KEY: original.id}
    )._action_assign()
    assert sum(original.quant_ids.mapped("reserved_quantity")) == 10
    other_type = operation.copy({
        "name": "Race split release other shipment",
        "sequence_code": "RACE624-SPLIT-OTHER",
        "wms_alternative_approval": False,
        "wms_scan_required": False,
        "create_backorder": "never",
        "reservation_method": "at_confirm",
    })
    other = env["stock.picking"].create({
        "picking_type_id": other_type.id,
        "location_id": env.ref("stock.stock_location_stock").id,
        "location_dest_id": env.ref("stock.stock_location_customers").id,
        "partner_id": source_pallet.owner_id.id,
        "owner_id": source_pallet.owner_id.id,
        "move_ids": [Command.create({
            "product_id": item.id, "product_uom_qty": 20,
            "uom_id": item.uom_id.id,
            "location_id": env.ref("stock.stock_location_stock").id,
            "location_dest_id": env.ref("stock.stock_location_customers").id,
            "wms_restrict_pallet_id": source_pallet.id,
        })],
    })
    other.action_confirm()
    other.action_assign()
    assert sum(other.move_line_ids.mapped("quantity_product_uom")) == 20
    other.move_line_ids.picked = True
    other.button_validate()
    assert other.state == "done"
    assert sum(original.quant_ids.mapped("reserved_quantity")) == 10
    remainder.action_cancel()
    assert remainder.state == "cancel"
    assert replacement.return_declared_datetime
    assert not sum(original.quant_ids.mapped("reserved_quantity"))
    operation.reservation_method = previous_method
    operation.reservation_days_before = previous_days
    return "proved source release kept the valid remainder proof"


def run(env):
    """Two approved-proposal contenders, then approval versus native assign."""
    if not env.cr.dbname.startswith("task565_alt_race_"):
        raise AssertionError("run only on an owned task565_alt_race_* disposable DB")
    product, pallet, picking, proposal, _coordinator = _fixture(env)
    first_product = product("RACE565-ONE")
    originals = [
        pallet(first_product, "RACE565-A"),
        pallet(first_product, "RACE565-B"),
    ]
    first_pick = picking(first_product)
    second_pick = picking(first_product)
    first_original = next(
        item for item in originals
        if item.package_id == first_pick.move_line_ids.package_id
    )
    second_original = next(
        item for item in originals
        if item.package_id == second_pick.move_line_ids.package_id
    )
    assert first_original != second_original
    assert first_pick.move_line_ids.package_id == first_original.package_id
    assert second_pick.move_line_ids.package_id == second_original.package_id
    candidate = pallet(first_product, "RACE565-C")
    first_proposal = proposal(first_pick, first_original, candidate)
    second_proposal = proposal(second_pick, second_original, candidate)
    env.cr.commit()
    first_race = _run_race(env, first_proposal.id, second_proposal)
    _assert_package(env, candidate.package_id, first_proposal, second_proposal)
    with env.registry.cursor() as cursor:
        local = api.Environment(cursor, env.uid, dict(env.context))
        assert local["stock.picking"].browse(second_pick.id).move_line_ids.package_id.id == (
            second_original.package_id.id
        )
        try:
            local["wms.alternative.pallet.proposal"].browse(
                second_proposal.id
            ).with_user(_coordinator).action_approve()
        except UserError:
            cursor.rollback()
        else:
            raise AssertionError("retry allocated an unavailable candidate")

    second_product = product("RACE565-TWO")
    third_original = pallet(second_product, "RACE565-D")
    third_pick = picking(second_product)
    assert third_pick.move_line_ids.package_id == third_original.package_id
    native_candidate = pallet(second_product, "RACE565-E")
    third_proposal = proposal(third_pick, third_original, native_candidate)
    native_pick = picking(second_product, imposed=native_candidate, assign=False)
    env.cr.commit()
    native_race = _run_race(env, third_proposal.id, native_pick, native=True)
    _assert_package(env, native_candidate.package_id, third_proposal)
    with env.registry.cursor() as cursor:
        local = api.Environment(cursor, env.uid, dict(env.context))
        local["stock.picking"].browse(native_pick.id).action_assign()
        assert not local["stock.picking"].browse(native_pick.id).move_line_ids
        cursor.rollback()

    # Existing bound plans remain protected after the last type flag is off.
    flag_off_product = product("RACE565-FLAG-OFF")
    flag_off_originals = [
        pallet(flag_off_product, "RACE565-F"),
        pallet(flag_off_product, "RACE565-G"),
    ]
    flag_off_first = picking(flag_off_product)
    flag_off_second = picking(flag_off_product)
    flag_off_first_original = next(
        item for item in flag_off_originals
        if item.package_id == flag_off_first.move_line_ids.package_id
    )
    flag_off_second_original = next(
        item for item in flag_off_originals
        if item.package_id == flag_off_second.move_line_ids.package_id
    )
    assert flag_off_first_original != flag_off_second_original
    flag_off_candidate = pallet(flag_off_product, "RACE565-H")
    flag_off_first_proposal = proposal(
        flag_off_first, flag_off_first_original, flag_off_candidate
    )
    flag_off_second_proposal = proposal(
        flag_off_second, flag_off_second_original, flag_off_candidate
    )
    flag_off_native_product = product("RACE565-FLAG-OFF-NATIVE")
    flag_off_native_original = pallet(flag_off_native_product, "RACE565-I")
    flag_off_native_first = picking(flag_off_native_product)
    assert flag_off_native_first.move_line_ids.package_id == (
        flag_off_native_original.package_id
    )
    flag_off_native_candidate = pallet(flag_off_native_product, "RACE565-J")
    flag_off_native_proposal = proposal(
        flag_off_native_first, flag_off_native_original, flag_off_native_candidate
    )
    flag_off_native_second = picking(
        flag_off_native_product, imposed=flag_off_native_candidate, assign=False
    )
    env.ref("stock.picking_type_out").wms_alternative_approval = False
    env.cr.commit()
    with env.registry.cursor() as cursor:
        local = api.Environment(cursor, env.uid, dict(env.context))
        cursor.execute("SELECT xmin::text FROM stock_package WHERE id = %s", [
            flag_off_candidate.package_id.id,
        ])
        before_version = cursor.fetchone()[0]
        local["stock.package"].browse(
            flag_off_candidate.package_id.id
        )._wms_lock_alternative_packages()
        cursor.execute("SELECT xmin::text FROM stock_package WHERE id = %s", [
            flag_off_candidate.package_id.id,
        ])
        assert cursor.fetchone()[0] != before_version, (
            "retained proposal lost its package mutex after policy disable"
        )
        cursor.commit()
    flag_off_race = _run_race(
        env, flag_off_first_proposal.id, flag_off_second_proposal
    )
    _assert_package(
        env, flag_off_candidate.package_id,
        flag_off_first_proposal, flag_off_second_proposal,
    )
    flag_off_native_race = _run_race(
        env, flag_off_native_proposal.id, flag_off_native_second, native=True
    )
    _assert_package(
        env, flag_off_native_candidate.package_id, flag_off_native_proposal
    )
    env.ref("stock.picking_type_out").wms_alternative_approval = True
    metadata_product = product("RACE565-METADATA")
    metadata_original = pallet(metadata_product, "RACE565-M")
    metadata_pick = picking(metadata_product)
    assert metadata_pick.move_line_ids.package_id == metadata_original.package_id
    metadata_candidate = pallet(metadata_product, "RACE565-N")
    metadata_proposal = proposal(
        metadata_pick, metadata_original, metadata_candidate
    )
    env.cr.commit()
    metadata_race = _run_metadata_race(
        env, metadata_proposal.id, metadata_candidate.id
    )
    quant_product = product("RACE565-QUANT-LOT")
    quant_original = pallet(quant_product, "RACE565-Q")
    quant_pick = picking(quant_product)
    assert quant_pick.move_line_ids.package_id == quant_original.package_id
    quant_candidate = pallet(quant_product, "RACE565-R")
    quant_proposal = proposal(quant_pick, quant_original, quant_candidate)
    changed_lot = env["stock.lot"].create({
        "name": "RACE565-LOT-CHANGED", "product_id": quant_product.id,
    })
    env.cr.commit()
    quant_lot_race = _run_metadata_race(
        env, quant_proposal.id, quant_candidate.id,
        quant_id=quant_candidate.package_id.quant_ids.id, lot_id=changed_lot.id,
    )
    unrelated_company = env["res.company"].create({
        "name": "Race unrelated company 565", "wms_3pl": True,
    })
    unrelated_location = env["stock.location"].create({
        "name": "Race unrelated stock 565", "usage": "internal",
        "company_id": unrelated_company.id,
    })
    unrelated_package = env["stock.package"].create({
        "name": "RACE565-UNRELATED",
    })
    env["stock.quant"].with_company(unrelated_company).create({
        "product_id": first_product.id,
        "location_id": unrelated_location.id,
        "quantity": 1,
        "package_id": unrelated_package.id,
    })
    env.cr.commit()
    with env.registry.cursor() as cursor:
        local = api.Environment(cursor, env.uid, dict(env.context))
        package = local["stock.package"].browse(unrelated_package.id)
        assert package.company_id.id == unrelated_company.id
        cursor.execute("SELECT xmin::text FROM stock_package WHERE id = %s", [
            package.id,
        ])
        before_version = cursor.fetchone()[0]
        package._wms_lock_alternative_packages()
        cursor.execute("SELECT xmin::text FROM stock_package WHERE id = %s", [
            package.id,
        ])
        assert cursor.fetchone()[0] == before_version, (
            "a company without either policy acquired the package mutex"
        )
    split_release = run_split_release_chain(
        env, (product, pallet, picking, proposal, _coordinator)
    )
    _logger.info(
        "RACE_OK %s %s %s %s METADATA %s QUANT_LOT %s SPLIT_RELEASE %s",
        first_race["second"], native_race["second"], flag_off_race["second"],
        flag_off_native_race["second"], metadata_race["approval"],
        quant_lot_race["approval"], split_release,
    )
