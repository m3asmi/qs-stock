# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Assigned outbound work resumed after a pallet report."""

from datetime import date

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


PHOTO = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/"
    "aAAAAABJRU5ErkJggg=="
)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestResumableDeliveries(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picking_type_out.wms_swap_approval_required = True
        stock = cls.env.ref("stock.group_stock_user").id
        lot_groups = [
            cls.env.ref("stock.group_tracking_lot").id,
            cls.env.ref("stock.group_production_lot").id,
        ]
        cls.picker, cls.other_picker, cls.coordinator = cls.env["res.users"].create([
            {
                "name": name,
                "login": name,
                "group_ids": [Command.set(groups)],
            }
            for name, groups in (
                ("resume.picker", [stock, *lot_groups]),
                ("resume.other.picker", [stock, *lot_groups]),
                (
                    "resume.coordinator",
                    [stock, *lot_groups, cls.env.ref(
                        "wms_security.group_coordinateur_logistique"
                    ).id],
                ),
            )
        ])

    def _exit(self):
        product = self._make_product("Resume product", "RESUME-PROD")
        packages = self.env["stock.package"]
        for suffix in "ABC":
            pallet = self._make_pallet(
                product, 30, owner=self.alpha,
                expiry_date=date(2027, 5, 1), name="RESUME-%s" % suffix,
            )
            pallet.package_id.quant_ids.owner_id = self.alpha
            packages |= pallet.package_id
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 40,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 2)
        return picking, reserved, packages - reserved

    def _report(self, picking, package, physical_move="never_moved"):
        wizard = self.env["wms.pallet.issue.wizard"].with_user(self.picker).create({
            "picking_id": picking.id,
            "planned_package_id": package.id,
            "photo": PHOTO,
            "physical_move_declaration": physical_move,
        })
        wizard.action_confirm()
        return self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", package.id),
        ], order="id desc", limit=1)

    def test_list_has_one_card_with_each_live_action_and_return_first(self):
        picking, reserved, free = self._exit()
        first, second = reserved[0], reserved[1]
        return_report = self._report(picking, first, "needs_return")
        pick_report = self._report(picking, second)
        pick_report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        return_report.original_location_id.barcode = "RESUME-RETURN-POS"
        before = [(line.id, line.qty_picked) for line in picking.move_line_ids]
        actions = picking.with_user(self.picker)._wms_resume_actions()
        self.assertEqual([(kind, report) for kind, report, _package in actions], [
            ("return", return_report), ("pick", pick_report),
        ])
        self.assertEqual(actions[0][2], first)
        self.assertEqual(actions[1][2], free)
        listed = self.picking_type_out.with_user(
            self.picker
        ).action_wms_resumable_deliveries()
        self.assertTrue(
            self.picking_type_out.with_user(self.picker).wms_has_resumable_deliveries
        )
        self.assertEqual(listed["display_name"], listed["name"])
        view = self.env.ref("wms_scan_enforce.view_picking_kanban_wms_resume")
        self.assertEqual(view.mode, "primary")
        self.assertEqual(listed["views"], [(view.id, "kanban")])
        self.assertIn("action_wms_resume_card", view.arch_db)
        self.assertIn("wms_resume_kanban", view.arch_db)
        self.assertEqual(
            self.env["stock.picking"].with_user(self.picker).search(
                listed["domain"]
            ), picking,
        )
        self.assertEqual(
            [item["report_id"] for item in picking.with_user(
                self.picker
            ).wms_resume_actions], [return_report.id, pick_report.id]
        )
        self.assertEqual(before, [
            (line.id, line.qty_picked) for line in picking.move_line_ids
        ])
        return_action = picking.with_user(self.picker).with_context(
            wms_resume_kind="return", wms_resume_report_id=return_report.id
        ).action_wms_resume()
        self.assertEqual(return_action["res_model"], "wms.pallet.issue.return.wizard")
        self.assertEqual(return_action["context"]["default_report_id"], return_report.id)
        with self.assertRaisesRegex(UserError, "Choose one of the pallet actions"):
            picking.with_user(self.picker).action_wms_resume_card()
        pick_action = picking.with_user(self.picker).with_context(
            wms_resume_kind="pick", wms_resume_report_id=pick_report.id
        ).action_wms_resume()
        self.assertEqual(pick_action["res_model"], "wiz.stock.barcodes.read.picking")

    def test_reassignment_and_consumed_action_are_rechecked(self):
        picking, reserved, free = self._exit()
        report = self._report(picking, reserved[0])
        self.assertFalse(picking.with_user(self.picker)._wms_resume_actions())
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        self.assertEqual(len(picking.with_user(self.picker)._wms_resume_actions()), 1)
        self.assertEqual(
            picking.with_user(self.picker).action_wms_resume_card()["res_model"],
            "wiz.stock.barcodes.read.picking",
        )
        picking.user_id = self.other_picker
        self.assertFalse(picking.with_user(self.picker)._wms_resume_actions())
        listed = self.picking_type_out.with_user(
            self.picker
        ).action_wms_resumable_deliveries()
        self.assertFalse(self.env["stock.picking"].with_user(
            self.picker
        ).search(listed["domain"]))
        with self.assertRaises(UserError):
            picking.with_user(self.picker).with_context(
                wms_resume_kind="pick", wms_resume_report_id=report.id
            ).action_wms_resume()
        with self.assertRaises(UserError):
            picking.with_user(self.picker).action_wms_resume_card()

    def test_approved_replacement_reserved_by_another_delivery_is_not_ready(self):
        picking, reserved, free = self._exit()
        report = self._report(picking, reserved[0])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Replacement checked"
        )
        self.assertEqual(
            picking.with_user(self.picker)._wms_resume_actions()[0][2], free
        )
        product = picking.move_ids.product_id
        other = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.other_picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 30,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        other.action_confirm()
        other.action_assign()
        self.assertGreater(sum(free.quant_ids.mapped("reserved_quantity")), 0)
        self.assertFalse(picking.with_user(self.picker)._wms_resume_actions())
        listed = self.picking_type_out.with_user(
            self.picker
        ).action_wms_resumable_deliveries()
        self.assertFalse(self.env["stock.picking"].with_user(
            self.picker
        ).search(listed["domain"]))
