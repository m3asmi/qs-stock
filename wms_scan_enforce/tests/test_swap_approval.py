# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Coordinator approval of an outbound pallet change (spec outbound-swap-coordinator-approval)."""

from datetime import date

from lxml import etree

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

REASON = "Palette réservée inaccessible"


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestSwapApproval(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picking_type_out.wms_swap_approval_required = True
        groups = [cls.env.ref(xmlid).id for xmlid in (
            "stock.group_stock_user", "stock.group_tracking_lot", "stock.group_production_lot"
        )]
        cls.picker, cls.coordinator = cls.env["res.users"].create([
            {"name": login, "login": login, "group_ids": [Command.set(group_ids)]}
            for login, group_ids in (
                ("approval.picker", groups),
                ("approval.coordinator", groups + [
                    cls.env.ref("wms_security.group_coordinateur_logistique").id
                ]),
            )
        ])
        cls.exits = 0

    def _exit(self):
        """10 cartons of a new article with two pallets of 30: one reserved, one free."""
        self.exits += 1
        code = "PAP-%s" % self.exits
        self.product = self._make_product("Article %s" % code, code)
        packages = self.env["stock.package"]
        for suffix in ("A", "B"):
            pallet = self._make_pallet(
                self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
                name="%s-%s" % (code, suffix),
            )
            pallet.package_id.quant_ids.owner_id = self.alpha
            packages |= pallet.package_id
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id, "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id, "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id, "product_uom_qty": 10,
                "uom_id": self.product.uom_id.id, "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 1)
        return picking, reserved, packages - reserved

    def _scan(self, picking, package, user, reason=None, qty=10):
        action = picking.with_user(user).action_barcode_scan()
        wizard = self.env["wiz.stock.barcodes.read.picking"].with_user(user)
        screen = wizard.browse(action["res_id"])
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, package, screen.message)
        screen.product_qty = qty
        if reason:
            screen.wms_swap_reason = reason
        self.assertTrue(screen.action_confirm(), screen.message)
        return picking.move_line_ids.filtered(lambda line: line.package_id == package)

    def _swap(self, user=None):
        picking, reserved, other = self._exit()
        line = self._scan(picking, other, user or self.picker, REASON)
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)
        return picking, reserved, other, line

    def _messages(self, picking, *texts):
        return picking.message_ids.filtered(lambda m: all(t in (m.body or "") for t in texts))

    def _stock_state(self, picking):
        quants = self.env["stock.quant"].search([("product_id", "=", self.product.id)], order="id")
        return (
            [(q.id, q.quantity, q.reserved_quantity, q.package_id.id) for q in quants],
            [(ml.id, ml.quantity, ml.qty_picked, ml.package_id.id)
             for ml in picking.move_line_ids.sorted("id")],
        )

    def _assert_validation_refused(self, picking, other, reserved):
        with self.assertRaises(UserError) as caught:
            picking.with_user(self.picker).button_validate()
        self.assertIn(other.name, str(caught.exception))
        self.assertIn(reserved.name, str(caught.exception))
        with self.assertRaises(UserError):
            picking._action_done()

    def test_pending_swap_blocks_until_a_coordinator_approves(self):
        picking, reserved, other, line = self._swap()
        self.assertEqual(line.wms_swap_approval_state, "pending")
        self.assertFalse(line.wms_swap_decided_by_id)
        self.assertTrue(self._messages(picking, other.name, reserved.name, REASON))
        self._assert_validation_refused(picking, other, reserved)
        with self.assertRaises(AccessError):
            line.with_user(self.picker).action_wms_swap_approve()
        with self.assertRaises(AccessError):
            line.with_user(self.picker).action_wms_swap_refuse()
        self.assertEqual(line.wms_swap_approval_state, "pending")
        before = self._stock_state(picking)
        line.with_user(self.coordinator).action_wms_swap_approve()
        self.assertEqual(line.wms_swap_approval_state, "approved")
        self.assertEqual(line.wms_swap_decided_by_id, self.coordinator)
        self.assertTrue(line.wms_swap_decided_datetime)
        self.assertTrue(self._messages(picking, self.coordinator.name, other.name))
        self.assertEqual(self._stock_state(picking), before, "nothing else moves")
        picking.with_user(self.picker).button_validate()
        self.assertEqual(picking.state, "done")

    def test_a_recorded_state_decides_whatever_the_option_says_since(self):
        picking, reserved, other, line = self._swap()
        free_type = self.picking_type_out.copy({
            "name": "Sortie sans approbation", "wms_swap_approval_required": False,
            "wms_scan_required": True,
        })
        self.assertTrue(free_type._wms_scan_enforced())
        self.assertFalse(free_type._wms_swap_approval_enforced())
        picking.picking_type_id = free_type
        self._assert_validation_refused(picking, other, reserved)
        picking.picking_type_id = self.picking_type_out
        self.picking_type_out.wms_swap_approval_required = False
        self._assert_validation_refused(picking, other, reserved)
        with self.assertRaisesRegex(UserError, "subject to approval"):
            line.with_user(self.picker).write({"package_id": reserved.id})
        line.with_user(self.coordinator).action_wms_swap_approve()
        picking.with_user(self.picker).button_validate()
        self.assertEqual(picking.state, "done")

    def test_coordinator_approves_his_own_swap(self):
        picking, _reserved, _other, line = self._swap(user=self.coordinator)
        self.assertEqual(line.wms_swap_user_id, self.coordinator)
        line.with_user(self.coordinator).action_wms_swap_approve()
        picking.with_user(self.coordinator).button_validate()
        self.assertEqual(picking.state, "done")

    def test_refused_swap_blocks_until_deleted_and_rescanned(self):
        picking, reserved, other, line = self._swap()
        before = self._stock_state(picking)
        line.with_user(self.coordinator).action_wms_swap_refuse()
        self.assertEqual(line.wms_swap_approval_state, "refused")
        self.assertEqual(self._stock_state(picking), before, "nothing else moves")
        self._assert_validation_refused(picking, other, reserved)
        line.with_user(self.picker).unlink()
        rescanned = self._scan(picking, reserved, self.picker)
        self.assertFalse(rescanned.wms_swap_approval_state)
        picking.with_user(self.picker).button_validate()
        self.assertEqual(picking.state, "done")

    def test_a_decision_is_final_and_only_on_an_existing_line(self):
        _picking, _reserved, other, line = self._swap()
        coordinator_line = line.with_user(self.coordinator)
        coordinator_line.action_wms_swap_approve()
        for action in ("action_wms_swap_approve", "action_wms_swap_refuse"):
            with self.subTest(action=action), self.assertRaises(UserError) as caught:
                getattr(coordinator_line, action)()
            self.assertIn(other.name, str(caught.exception))
        self.assertEqual(line.wms_swap_approval_state, "approved")
        removed = self._swap()[3].with_user(self.coordinator)
        removed.sudo().unlink()
        with self.assertRaises(UserError):
            removed.action_wms_swap_refuse()

    def test_decision_fields_are_not_written_by_rpc(self):
        picking, _reserved, _other, line = self._swap()
        forged = {"_wms_scan_enforce_pallet_swap_guard": True}
        for user in (self.coordinator, self.env.user):
            for vals in (
                {"wms_swap_approval_state": "approved"},
                {"wms_swap_decided_by_id": user.id},
                {"wms_swap_decided_datetime": "2026-11-15 10:00:00"},
            ):
                for target in (line.with_user(user), line.with_user(user).with_context(**forged)):
                    with self.subTest(user=user.login, vals=vals), self.assertRaises(AccessError):
                        target.write(vals)
        vals = {
            "picking_id": picking.id, "move_id": picking.move_ids.id,
            "product_id": self.product.id, "location_id": self.shelf.id,
            "location_dest_id": self.customer_loc.id,
        }
        lines = self.env["stock.move.line"]
        for model, extra in (
            (lines, {"wms_swap_approval_state": "approved"}),
            (lines.with_user(self.picker).with_context(
                default_wms_swap_approval_state="approved"), {}),
        ):
            with self.subTest(extra=extra), self.assertRaises(AccessError):
                model.create(dict(vals, **extra))
        with self.assertRaisesRegex(AccessError, "recorded by the scan"):
            self.env["ir.default"].with_user(self.picker).set(
                "stock.move.line", "wms_swap_approval_state", "approved", user_id=self.picker.id
            )
        self.assertEqual(line.wms_swap_approval_state, "pending")

    def test_swap_line_keeps_its_exit_and_its_pallet(self):
        picking, reserved, other, line = self._swap()
        elsewhere = self._exit()[0]
        picker_line = line.with_user(self.picker)
        forged = {"_wms_scan_enforce_swap_lock_bypass": True}
        for target in (picker_line, picker_line.with_context(**forged)):
            for vals in ({"picking_id": elsewhere.id}, {"move_id": elsewhere.move_ids.id}):
                refused = self.assertRaisesRegex(UserError, "subject to approval")
                with self.subTest(vals=vals), refused:
                    target.write(vals)
        # Its stock move keeps the exit too, superuser included.
        for move in (line.move_id.with_user(self.picker), line.move_id):
            with self.assertRaisesRegex(UserError, "subject to approval"):
                move.write({"picking_id": elsewhere.id})
        picker_line.write({"picking_id": picking.id, "package_id": other.id})
        line.with_user(self.coordinator).action_wms_swap_approve()
        for vals in (
            {"package_id": reserved.id},
            {"quant_id": reserved.quant_ids.id},
            {"quant_id": reserved.quant_ids.id, "package_id": other.id},
        ):
            with self.subTest(vals=vals), self.assertRaisesRegex(UserError, "subject to approval"):
                picker_line.write(vals)
        self.assertEqual((line.picking_id, line.package_id), (picking, other))
        self.assertEqual(line.move_id.picking_id, picking)

    def test_backorder_carries_an_approved_swap_line(self):
        picking, _reserved, other = self._exit()
        line = self._scan(picking, other, self.picker, REASON, qty=6)
        line.with_user(self.coordinator).action_wms_swap_approve()
        picking._action_done()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 4)
        # Split by hand: core moves the line itself to the new exit.
        picking, _reserved, other, line = self._swap()
        line.with_user(self.coordinator).action_wms_swap_approve()
        backorder = picking._create_backorder(backorder_moves=picking.move_ids)
        self.assertEqual(line.picking_id, backorder)
        self.assertEqual(line.move_id.picking_id, backorder)
        # A merge moves the line onto the kept move: refused into another exit, not within.
        move = line.move_id
        foreign = move.copy({"picking_id": self._exit()[0].id, "product_uom_qty": 1})
        kept = move.copy({"product_uom_qty": 1})
        (foreign | kept)._action_confirm(merge=False)
        with self.assertRaisesRegex(UserError, "subject to approval"):
            move._merge_moves(merge_into=foreign)
        self.assertEqual(line.move_id, move)
        self.assertEqual(move._merge_moves(merge_into=kept), kept)

    def test_cancelled_exit_blocks_nothing(self):
        picking, _reserved, _other, line = self._swap()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        picking._wms_check_swap_approval()
        self.assertNotIn(picking, self._to_approve())
        self.assertFalse(line.exists())

    def test_policy_off_keeps_todays_swap(self):
        self.picking_type_out.wms_swap_approval_required = False
        picking, _reserved, _other, line = self._swap()
        self.assertFalse(line.wms_swap_approval_state)
        self.assertFalse(line.wms_swap_decided_by_id)
        self.assertFalse(line.wms_swap_decided_datetime)
        self.assertFalse(self._messages(picking, "Pallet change to approve"))
        picking.with_user(self.picker).button_validate()
        self.assertEqual(picking.state, "done")

    def _to_approve(self):
        view = self.env["stock.picking"].get_view(
            self.env.ref("stock.view_picking_internal_search").id, "search"
        )
        arch = etree.fromstring(view["arch"])
        domain = arch.xpath("//filter[@name='wms_swap_to_approve']")[0].get("domain")
        return self.env["stock.picking"].search(safe_eval(domain))

    def test_to_approve_filter_finds_pending_exits(self):
        pending, _reserved, _other, _line = self._swap()
        approved, _reserved, _other, line = self._swap()
        line.with_user(self.coordinator).action_wms_swap_approve()
        found = self._to_approve()
        self.assertIn(pending, found)
        self.assertNotIn(approved, found)
