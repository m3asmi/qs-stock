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
from datetime import date
from io import BytesIO

from PIL import Image

from odoo import api
from odoo.exceptions import UserError
from odoo.fields import Command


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
    _logger.info(
        "RACE_OK %s %s %s %s METADATA %s QUANT_LOT %s", first_race["second"],
        native_race["second"], flag_off_race["second"],
        flag_off_native_race["second"], metadata_race["approval"],
        quant_lot_race["approval"],
    )
