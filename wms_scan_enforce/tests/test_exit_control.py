# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Exit control by a coordinator who did not prepare the exit (spec outbound-exit-control)."""

import unittest

from lxml import etree

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import new_test_user, tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

from ..models import stock_picking as sp

# The module, not the class: imported, the class would run its tests here too.
from . import test_swap_approval as swap

FORGED = {"_wms_scan_enforce_exit_control_guard": True}


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestExitControl(OutboundRequestCase):
    _exit = swap.TestSwapApproval._exit
    _scan = swap.TestSwapApproval._scan

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picking_type_out.wms_exit_control_required = True
        groups = [cls.env.ref(xmlid).id for xmlid in (
            "stock.group_stock_user", "stock.group_tracking_lot", "stock.group_production_lot"
        )]
        coordinator = groups + [cls.env.ref("wms_security.group_coordinateur_logistique").id]
        cls.picker, cls.controller, cls.other = cls.env["res.users"].create([
            {"name": login, "login": login, "group_ids": [Command.set(group_ids)]}
            for login, group_ids in (
                ("control.picker", groups), ("control.controller", coordinator),
                ("control.other", coordinator),
            )
        ])
        cls.shipment_admin = cls.env["res.users"].create({
            "name": "shipment.admin", "login": "control.shipment.admin",
            "group_ids": [Command.set([
                cls.env.ref("wms_security.group_shipment_administrator").id,
                cls.env.ref("stock.group_stock_user").id,
                cls.env.ref("stock.group_tracking_lot").id,
                cls.env.ref("stock.group_production_lot").id,
            ])],
        })
        cls.exits = 0

    def _prepared(self, user=None, qty=10):
        picking, reserved, _free = self._exit()
        self._scan(picking, reserved, user or self.picker, qty=qty)
        return picking

    def _refused(self, picking, text):
        for validate in (
            picking.with_user(self.picker).button_validate, picking._action_done,
            picking.move_ids._action_done,
        ):
            with self.subTest(validate=validate), self.assertRaisesRegex(UserError, text):
                validate()
        self.assertNotEqual(picking.state, "done")

    def _to_control(self):
        view = self.env["stock.picking"].get_view(
            self.env.ref("stock.view_picking_internal_search").id, "search"
        )
        arch = etree.fromstring(view["arch"])
        domain = arch.xpath("//filter[@name='wms_exit_to_control']")[0].get("domain")
        return self.env["stock.picking"].search(safe_eval(domain))

    def test_option_off_changes_nothing(self):
        self.picking_type_out.wms_exit_control_required = False
        picking = self._prepared()
        self.assertFalse(picking.wms_exit_control_state)
        picking.with_user(self.picker).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_exit_controller_id or picking.wms_exit_control_datetime)
        self.assertFalse(picking.wms_exit_scanner_ids)

    def test_coordinator_who_did_not_scan_controls(self):
        picking = self._prepared()
        self.assertEqual(picking.wms_exit_control_state, "prepared")
        self.assertEqual(picking.wms_exit_scanner_ids, self.picker)
        self._refused(picking, "must be controlled")
        with self.assertRaises(AccessError):
            picking.with_user(self.picker).action_wms_exit_control()
        picking.with_user(self.controller).action_wms_exit_control()
        self.assertEqual(picking.wms_exit_controller_id, self.controller)
        self.assertTrue(picking.wms_exit_control_datetime)
        self.assertEqual(picking.wms_exit_control_state, "controlled")
        with self.assertRaisesRegex(UserError, "already controlled"):
            picking.with_user(self.other).action_wms_exit_control()
        self.assertEqual(picking.wms_exit_controller_id, self.controller)
        self.assertTrue(picking.message_ids.filtered(
            lambda m: self.controller.name in (m.body or "")
        ))
        picking.with_user(self.picker).button_validate()
        self.assertEqual(picking.state, "done")

    def test_a_scanner_never_controls_and_unprepared_is_refused(self):
        # A rescan of the same line by another keeps the first scanner.
        picking, reserved, _free = self._exit()
        line = self._scan(picking, reserved, self.controller, qty=5)
        self.assertEqual(self._scan(picking, reserved, self.picker, qty=5), line)
        self.assertEqual(picking.wms_exit_scanner_ids, self.controller | self.picker)
        with self.assertRaisesRegex(AccessError, "scanned a line"):
            picking.with_user(self.controller).action_wms_exit_control()
        picking.with_user(self.other).action_wms_exit_control()
        self.assertEqual(picking.wms_exit_controller_id, self.other)
        unprepared = self._exit()[0]
        self.assertEqual(unprepared.wms_exit_control_state, "preparing")
        with self.assertRaisesRegex(UserError, "not prepared"):
            unprepared.with_user(self.controller).action_wms_exit_control()
        self.picking_type_out.wms_exit_control_required = False
        with self.assertRaisesRegex(UserError, "does not require"):
            self._prepared().with_user(self.controller).action_wms_exit_control()

    def test_shipment_administrator_controls_own_preparation(self):
        admin = self.shipment_admin
        picking = self._prepared(user=admin)
        self.assertEqual(picking.wms_exit_scanner_ids, admin)
        self.assertEqual(picking.wms_exit_control_state, "prepared")
        self._refused(picking, "must be controlled")
        picking.with_user(admin).action_wms_exit_control()
        self.assertEqual(picking.wms_exit_controller_id, admin)
        self.assertEqual(picking.wms_exit_control_state, "controlled")
        self.assertTrue(picking.message_ids.filtered(
            lambda message: admin.name in (message.body or "")
            and "own preparation" in (message.body or "")
        ))
        line = picking.move_line_ids
        line.with_user(admin).write({"location_dest_id": self.customer_loc.id})
        self.assertEqual(picking.wms_exit_control_state, "prepared")
        self._refused(picking, "must be controlled")
        picking.with_user(admin).action_wms_exit_control()
        self.assertEqual(picking.wms_exit_controller_id, admin)
        shipment_tier = self.env.ref(
            "wms_picking_workflow.tier_def_outgoing_n2", raise_if_not_found=False
        )
        if shipment_tier:
            picking.request_validation()
            picking.with_user(admin).validate_tier()
            self.assertEqual(picking.review_ids.done_by, admin)
        picking.with_user(admin).button_validate()
        self.assertEqual(picking.state, "done")

    def test_shipment_approval_alone_cannot_control_own_scan(self):
        group = self.env.ref(
            "wms_picking_workflow.group_shipping_second_check",
            raise_if_not_found=False,
        )
        if not group:
            self.skipTest("shipment approval module is not installed")
        approver = self.env["res.users"].create({
            "name": "approval.only", "login": "control.approval.only",
            "group_ids": [Command.set([
                self.env.ref("stock.group_stock_user").id,
                self.env.ref("stock.group_tracking_lot").id,
                self.env.ref("stock.group_production_lot").id,
                group.id,
            ])],
        })
        picking = self._prepared(user=approver)
        with self.assertRaises(AccessError):
            picking.with_user(approver).action_wms_exit_control()
        self.assertFalse(picking.wms_exit_controller_id)

    def test_a_change_after_the_control_voids_it(self):
        picking = self._prepared()
        picking.with_user(self.controller).action_wms_exit_control()
        line = picking.move_line_ids
        # Same transaction: the change voids it, whatever the clock.
        line.with_user(self.picker).write({"location_dest_id": self.customer_loc.id})
        self.assertFalse(picking.wms_exit_controller_id or picking.wms_exit_control_datetime)
        self.assertEqual(picking.wms_exit_control_state, "prepared")
        self._refused(picking, "must be controlled")
        picking.with_user(self.other).action_wms_exit_control()
        self.assertEqual(picking.wms_exit_control_state, "controlled")
        line.with_user(self.picker).unlink()
        self.assertFalse(picking.wms_exit_control_datetime)
        self.assertEqual(picking.wms_exit_control_state, "preparing")

    def test_control_and_scan_author_are_not_forged(self):
        picking = self._prepared()
        for user in (self.controller, self.env.user):
            for vals in (
                {"wms_exit_controller_id": user.id},
                {"wms_exit_control_datetime": "2026-11-16 10:00:00"},
                {"wms_exit_scanner_ids": [Command.clear()]},
            ):
                as_user = picking.with_user(user)
                for target in (as_user, as_user.with_context(**FORGED)):
                    with self.subTest(user=user.login, vals=vals), self.assertRaises(AccessError):
                        target.write(vals)
        internal = self.picking_type_out.warehouse_id.with_context(active_test=False).int_type_id
        vals = {
            "picking_type_id": internal.id, "location_id": self.stock.id,
            "location_dest_id": self.stock.id,
        }
        pickings = self.env["stock.picking"].with_user(self.controller)
        count = pickings.search_count([])
        for model, extra in (
            (pickings, {"wms_exit_controller_id": self.controller.id}),
            (pickings.with_context(default_wms_exit_control_datetime="2026-11-16 10:00:00"), {}),
        ):
            # unittest's, without Odoo's savepoint: a refusal after the insert would keep the row.
            with self.subTest(extra=extra), unittest.TestCase.assertRaises(self, AccessError):
                model.create(dict(vals, **extra))
        self.assertEqual(pickings.search_count([]), count)
        with self.assertRaises(AccessError):
            self.env["ir.default"].with_user(self.picker).set(
                "stock.picking", "wms_exit_controller_id", self.picker.id, user_id=self.picker.id
            )
        self.assertFalse(picking.wms_exit_controller_id)
        self.assertEqual(picking.wms_exit_scanner_ids, self.picker)
        # A time without its controller is no control.
        picking.with_context(**{sp._EXIT_CONTROL_GUARD_KEY: sp._EXIT_CONTROL_GUARD}).write(
            {"wms_exit_control_datetime": self.env.cr.now()}
        )
        self.assertEqual(picking.wms_exit_control_state, "prepared")
        self._refused(picking, "must be controlled")

    def test_backorder_and_copy_start_uncontrolled(self):
        picking = self._prepared(qty=6)
        picking.with_user(self.controller).action_wms_exit_control()
        self.assertFalse(picking.copy().wms_exit_control_datetime)
        # Validate: the rest goes to the backorder without the wizard (CDC v3
        # §7.2), and the validation does not void the control.
        picking.with_user(self.picker).button_validate()
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertTrue(backorder)
        self.assertFalse(backorder.wms_exit_controller_id or backorder.wms_exit_control_datetime)
        self.assertEqual(backorder.wms_exit_control_state, "preparing")
        # Scanned lines moved to a backorder keep their mark: their scanner still may not control.
        parent = self._prepared(user=self.controller)
        backorder = parent._create_backorder(backorder_moves=parent.move_ids)
        self.assertEqual(backorder.wms_exit_control_state, "prepared")
        self.assertFalse(backorder.wms_exit_scanner_ids)
        with self.assertRaisesRegex(AccessError, "scanned a line"):
            backorder.with_user(self.controller).action_wms_exit_control()
        backorder.with_user(self.other).action_wms_exit_control()
        self.assertEqual(backorder.wms_exit_controller_id, self.other)

    def test_to_control_filter_and_cancelled_exit(self):
        prepared = self._prepared()
        controlled = self._prepared()
        controlled.with_user(self.controller).action_wms_exit_control()
        preparing = self._exit()[0]
        found = self._to_control()
        self.assertIn(prepared, found)
        self.assertNotIn(controlled, found)
        self.assertNotIn(preparing, found)
        prepared.action_cancel()
        prepared._wms_check_exit_control()
        self.assertNotIn(prepared, self._to_control())

    def test_office_user_is_refused_by_the_stock_user_rule(self):
        # The control bookkeeping reads the line's exits without the caller's
        # rights: a user without a stock role gets the move line rule
        # (``wms_security``), not the stock move ACL, and the control stays.
        picking = self._prepared()
        picking.with_user(self.controller).action_wms_exit_control()
        office = new_test_user(self.env, login="control.office", groups="base.group_user")
        line = picking.move_line_ids.with_user(office)
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            line.write({"quantity": 2.0})
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            line.unlink()
        self.assertEqual(picking.wms_exit_controller_id, self.controller)
        self.assertEqual(picking.wms_exit_control_state, "controlled")
