# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Photo of a planned pallet issue before any alternative is picked."""

from datetime import date, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase
from odoo.addons.wms_scan_enforce.models.stock_move_line import with_scan_mark_guard
from odoo.addons.wms_scan_enforce.models.wms_pallet_issue_report import (
    create_pallet_issue_report,
)

PHOTO = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/"
    "aAAAAABJRU5ErkJggg=="
)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestPalletIssueReport(OutboundRequestCase):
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
        cls.picker, cls.coordinator = cls.env["res.users"].create(
            [
                {
                    "name": name,
                    "login": name,
                    "group_ids": [Command.set(groups)],
                }
                for name, groups in (
                    ("issue.picker", [stock, *lot_groups]),
                    (
                        "issue.coordinator",
                        [
                            stock,
                            *lot_groups,
                            cls.env.ref(
                                "wms_security.group_coordinateur_logistique"
                            ).id,
                        ],
                    ),
                )
            ]
        )
        cls.exits = 0

    def _exit(self, qty=10, pallet_count=2):
        self.exits += 1
        self.product = self._make_product(
            "Article issue %s" % self.exits, "PIR-%s" % self.exits
        )
        packages = self.env["stock.package"]
        for suffix in "ABC"[:pallet_count]:
            pallet = self._make_pallet(
                self.product,
                30,
                owner=self.alpha,
                expiry_date=date(2027, 5, 1),
                name="PIR-%s-%s" % (self.exits, suffix),
            )
            pallet.package_id.quant_ids.owner_id = self.alpha
            packages |= pallet.package_id
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.alpha.id,
                "owner_id": self.alpha.id,
                "user_id": self.picker.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": qty,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 2 if qty > 30 else 1)
        return picking, reserved, packages - reserved

    def _stock_state(self, picking):
        quants = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id)], order="id"
        )
        return (
            [
                (q.id, q.quantity, q.reserved_quantity, q.package_id.id)
                for q in quants
            ],
            [
                (line.id, line.quantity, line.qty_picked, line.package_id.id)
                for line in picking.move_line_ids.sorted("id")
            ],
        )

    def _scan_screen(self, picking, package, user):
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(user)
            .browse(picking.with_user(user).action_barcode_scan()["res_id"])
        )
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, package, screen.message)
        screen.product_qty = 10
        return screen

    def _scan(self, picking, package, user, reason=None):
        screen = self._scan_screen(picking, package, user)
        if reason:
            screen.wms_swap_reason = reason
        self.assertTrue(screen.action_confirm(), screen.message)
        return picking.move_line_ids.filtered(
            lambda line: line.package_id == package
        )

    def _report_wizard(self, picking, package, user=None):
        user = user or self.picker
        scan = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(user)
            .browse(picking.with_user(user).action_barcode_scan()["res_id"])
        )
        action = scan.action_wms_open_pallet_issue_report()
        self.assertNotIn("res_id", action)
        self.assertEqual(action["context"]["default_picking_id"], picking.id)
        return self.env["wms.pallet.issue.wizard"].with_user(user).create({
            "picking_id": picking.id,
            "planned_package_id": package.id,
            "photo": PHOTO,
            "physical_move_declaration": "never_moved",
        })

    def test_report_is_immutable_idempotent_and_changes_no_stock(self):
        picking, reserved, _other = self._exit()
        before = self._stock_state(picking)
        wizard = self._report_wizard(picking, reserved)
        wizard.action_confirm()
        report = self.env["wms.pallet.issue.report"].search(
            [("picking_id", "=", picking.id)]
        )
        self.assertEqual(len(report), 1)
        self.assertEqual(report.planned_package_id, reserved)
        self.assertEqual(report.move_id, picking.move_ids)
        self.assertEqual(report.user_id, self.picker)
        self.assertTrue(report.reported_at)
        self.assertTrue(report.photo)
        self.assertIn(report, picking.wms_pallet_issue_report_ids)
        direct_action = picking.with_user(self.coordinator).action_wms_pallet_issue_reports()
        self.assertEqual(direct_action["res_model"], "wms.pallet.issue.report")
        self.assertEqual(direct_action["domain"], [("picking_id", "=", picking.id)])
        self.assertEqual(self._stock_state(picking), before)
        wizard.action_confirm()
        self.assertEqual(
            self.env["wms.pallet.issue.report"].search_count(
                [("picking_id", "=", picking.id)]
            ),
            1,
        )
        for vals in ({"photo": False}, {"planned_package_id": False}):
            with self.assertRaises(AccessError):
                report.with_user(self.picker).write(vals)
        with self.assertRaises(AccessError):
            self.env["wms.pallet.issue.report"].sudo().create(
                {
                    "picking_id": picking.id,
                }
            )
        with self.assertRaises(AccessError):
            report.with_user(self.picker).unlink()

    def test_report_survives_cancellation_and_is_company_isolated(self):
        picking, reserved, _other = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search(
            [("picking_id", "=", picking.id)]
        )
        other_company = self.env["res.company"].create(
            {"name": "Other issue company"}
        )
        foreign = self.env["res.users"].create(
            {
                "name": "Foreign stock user",
                "login": "issue.foreign",
                "company_id": other_company.id,
                "company_ids": [Command.set([other_company.id])],
                "group_ids": [
                    Command.set([self.env.ref("stock.group_stock_user").id])
                ],
            }
        )
        self.assertFalse(
            self.env["wms.pallet.issue.report"]
            .with_user(foreign)
            .search([("id", "=", report.id)])
        )
        with self.assertRaises(AccessError):
            report.with_user(foreign).read(["photo"])
        backorder = picking._create_backorder_picking()
        self.assertTrue(backorder)
        self.assertEqual(report.picking_id, picking)
        picking.action_cancel()
        self.assertTrue(report.exists())
        self.assertEqual(report.planned_package_id, reserved)

    def test_report_requires_photo_assignment_policy_and_planned_pallet(self):
        picking, reserved, other = self._exit()
        wizard = self._report_wizard(picking, reserved)
        wizard.photo = False
        with self.assertRaises(UserError):
            wizard.action_confirm()
        wizard.photo = PHOTO
        wizard.planned_package_id = other
        with self.assertRaises(UserError):
            wizard.action_confirm()
        wizard.planned_package_id = reserved
        with self.assertRaises(AccessError):
            wizard.with_user(self.coordinator).action_confirm()
        self.picking_type_out.wms_swap_approval_required = False
        with self.assertRaises(UserError):
            wizard.action_confirm()
        self.assertFalse(self.env["wms.pallet.issue.report"].search([]))

    def test_existing_scans_and_other_planned_pallet_remain(self):
        picking, reserved, _other = self._exit(qty=40)
        self._report_wizard(picking, reserved[0]).action_confirm()
        self.assertFalse(picking.move_line_ids.filtered("qty_picked"))
        before = self._stock_state(picking)
        screen = self._scan_screen(picking, reserved[0], self.picker)
        self.assertFalse(screen.action_confirm())
        self.assertEqual(self._stock_state(picking), before)
        scanned = self._scan(picking, reserved[1], self.picker)
        self.assertTrue(scanned)

    def test_plus_n_and_direct_count_cannot_bypass_report(self):
        picking, reserved, _other = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        before = self._stock_state(picking)
        line = picking.move_line_ids.filtered(
            lambda candidate: candidate.package_id == reserved
        )
        with self.assertRaisesRegex(UserError, "unresolved photo report"):
            line.with_user(self.picker).write({"qty_picked": 1})
        screen = self._scan_screen(picking, reserved, self.picker)
        card = screen.todo_line_ids.filtered(
            lambda candidate: candidate.product_id == self.product
            and candidate.qty_done_rest > 0
        )
        self.assertEqual(len(card), 1)
        with self.assertRaisesRegex(UserError, "unresolved photo report"):
            card.operation_quantities()
        self.assertEqual(self._stock_state(picking), before)

    def test_old_approval_does_not_resolve_new_report(self):
        picking, _reserved, free = self._exit(qty=40, pallet_count=3)
        alternative = free[:1]
        line = self._scan(
            picking, alternative, self.picker, reason="Palette inaccessible"
        )
        self.assertEqual(len(line), 1)
        original = line.wms_swap_replaced_package_id
        line.with_user(self.coordinator).action_wms_swap_approve()
        self.assertEqual(line.wms_swap_approval_state, "approved")
        self._report_wizard(picking, original).action_confirm()
        screen = self._scan_screen(picking, original, self.picker)
        before = self._stock_state(picking)
        self.assertFalse(screen.action_confirm())
        self.assertEqual(self._stock_state(picking), before)

    def test_explicit_usable_decision_reopens_original(self):
        picking, reserved, _other = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        with self.assertRaises(AccessError):
            report.with_user(self.picker).action_wms_allow_original(
                "Palette intacte après contrôle"
            )
        report.with_user(self.coordinator).action_wms_allow_original(
            "Palette intacte après contrôle"
        )
        self.assertEqual(report.decision_ids[-1].decision, "original_usable")
        self.assertEqual(report.decision_ids[-1].user_id, self.coordinator)
        self.assertTrue(self._scan(picking, reserved, self.picker))
        with self.assertRaisesRegex(UserError, "already been decided"):
            report.with_user(self.coordinator).action_wms_refuse(
                "Refus tardif", original_usable=False
            )
        self.assertEqual(len(report.decision_ids), 1)

    def test_replacement_is_decided_before_scan_and_consumed_once(self):
        picking, reserved, free = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        before = self._stock_state(picking)
        screen = self._scan_screen(picking, free, self.picker)
        screen.wms_swap_reason = "Palette réservée endommagée"
        self.assertFalse(screen.action_confirm())
        self.assertEqual(self._stock_state(picking), before)
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Remplacement contrôlé"
        )
        screen = self._scan_screen(picking, free, self.picker)
        self.assertFalse(screen.wms_swap_required)
        self.assertFalse(screen.wms_swap_reason)
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(
            lambda candidate: candidate.package_id == free
        )
        self.assertEqual(line.wms_issue_report_id, report)
        self.assertEqual(line.wms_swap_approval_state, "approved")
        self.assertEqual(line.wms_swap_decided_by_id, self.coordinator)
        self.assertEqual(line.wms_swap_reason, "Remplacement contrôlé")

    def test_direct_swap_still_requires_a_picker_reason(self):
        picking, _reserved, free = self._exit(qty=20)
        screen = self._scan_screen(picking, free, self.picker)
        self.assertTrue(screen.wms_swap_required)
        self.assertFalse(screen.action_confirm())
        self.assertIn("reason for the change", screen.message)
        screen.wms_swap_reason = "Palette prévue inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(picking.move_line_ids.filtered(
            lambda line: line.package_id == free
        ).wms_swap_reason, "Palette prévue inaccessible")

    def test_approved_replacement_accepts_successive_partial_scans(self):
        picking, reserved, free = self._exit(qty=30)
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Remplacement de trente cartons"
        )
        first = self._scan(
            picking, free, self.picker, reason="Palette A inaccessible"
        )
        self.assertEqual(sum(first.mapped("qty_picked")), 10)
        second = self._scan(picking, free, self.picker)
        self.assertEqual(sum(second.mapped("qty_picked")), 20)
        self.assertEqual(len(second.filtered("qty_picked")), 2)
        for line in second.filtered("qty_picked"):
            self.assertEqual(line.wms_issue_report_id, report)
            self.assertEqual(line.wms_swap_approval_state, "approved")
        third = self._scan(picking, free, self.picker)
        self.assertEqual(sum(third.mapped("qty_picked")), 30)
        self.assertEqual(len(third.filtered("qty_picked")), 3)
        for line in third.filtered("qty_picked"):
            self.assertEqual(line.wms_issue_report_id, report)
            self.assertEqual(line.wms_swap_approval_state, "approved")

    def test_original_usable_decision_blocks_older_replacement(self):
        picking, original, replacement = self._exit(qty=30)
        self._report_wizard(picking, original).action_confirm()
        first = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Première décision"
        )
        self._scan(picking, replacement, self.picker)
        self._report_wizard(picking, original).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        latest.with_user(self.coordinator).action_wms_allow_original(
            "Originale finalement utilisable"
        )
        before = self._stock_state(picking)
        stale = self._scan_screen(picking, replacement, self.picker)
        self.assertFalse(stale.action_confirm())
        self.assertIn("photo report", stale.message)
        self.assertEqual(self._stock_state(picking), before)
        self.assertTrue(self._scan(picking, original, self.picker))
        self.assertEqual(len(latest.decision_ids), 1)

    def test_plus_n_redirects_reported_replacement_to_physical_scan(self):
        picking, original, replacement = self._exit(qty=20)
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Remplaçante approuvée"
        )
        self._scan(picking, replacement, self.picker)
        before = self._stock_state(picking)
        screen = self._scan_screen(picking, replacement, self.picker)
        card = screen.todo_line_ids.filtered(
            lambda candidate: candidate.product_id == self.product
            and candidate.qty_done_rest > 0
        )
        self.assertEqual(len(card), 1)
        with self.assertRaisesRegex(UserError, "Scan the pallet again"):
            card.operation_quantities()
        self.assertEqual(self._stock_state(picking), before)
        counted = self._scan(picking, replacement, self.picker)
        self.assertEqual(sum(counted.mapped("qty_picked")), 20)
        self.assertEqual(set(counted.mapped("wms_issue_report_id").ids), {
            report.id
        })

    def test_plus_n_keeps_other_planned_pallet_available(self):
        picking, reserved, free = self._exit(qty=40, pallet_count=3)
        planned_lines = picking.move_line_ids.sorted(
            key=lambda line: -line.quantity
        )
        reported, other = planned_lines[0].package_id, planned_lines[1].package_id
        self._report_wizard(picking, reported).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Autre palette prévue maintenue"
        )
        first = self._scan_screen(picking, other, self.picker)
        first.product_qty = 5
        self.assertTrue(first.action_confirm(), first.message)
        before = sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("qty_picked"))
        screen = self._scan_screen(picking, other, self.picker)
        card = screen.todo_line_ids.filtered(
            lambda candidate: candidate.product_id == self.product
            and candidate.qty_done_rest > 0
        )
        self.assertEqual(len(card), 1)
        card.operation_quantities()
        self.assertGreater(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("qty_picked")), before)
        self.assertFalse(picking.move_line_ids.filtered(
            lambda line: line.package_id == free and line.qty_picked
        ))

    def test_usable_reported_replacement_keeps_own_reservation(self):
        picking, original, replacement = self._exit(qty=30)
        self._report_wizard(picking, original).action_confirm()
        first_report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first_report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Remplaçante contrôlée"
        )
        first_scan = self._scan(picking, replacement, self.picker)
        self.assertEqual(sum(first_scan.mapped("qty_picked")), 10)
        before_reserved = sum(replacement.quant_ids.mapped("reserved_quantity"))
        self._report_wizard(picking, replacement).action_confirm()
        second_report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        second_report.with_user(self.coordinator).action_wms_allow_original(
            "Remplaçante vérifiée utilisable"
        )
        self.assertFalse(first_scan.filtered("qty_picked"))
        self.assertEqual(
            sum(replacement.quant_ids.mapped("reserved_quantity")),
            before_reserved,
        )
        resumed = self._scan_screen(picking, replacement, self.picker)
        self.assertFalse(resumed.wms_swap_reason)
        self.assertTrue(resumed.action_confirm(), resumed.message)
        counted = picking.move_line_ids.filtered(
            lambda line: line.package_id == replacement and line.qty_picked
        )
        self.assertTrue(counted)
        for line in counted:
            self.assertEqual(line.wms_issue_report_id, first_report)
            self.assertEqual(line.wms_swap_approval_state, "approved")

    def test_two_replacement_scans_leave_exact_native_remainder(self):
        picking, original, replacement = self._exit(qty=30)
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Remplacement partiel contrôlé"
        )
        self._scan(picking, replacement, self.picker)
        counted = self._scan(picking, replacement, self.picker)
        self.assertEqual(len(counted.filtered("qty_picked")), 2)
        self.assertEqual(sum(counted.mapped("qty_picked")), 20)
        self.assertEqual(set(counted.mapped("wms_issue_report_id").ids), {
            report.id
        })
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.product_uom_qty, 10)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 10)

    def test_policy_toggle_keeps_photo_audit_and_exact_partial(self):
        picking, original, replacement = self._exit(qty=30)
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Décision avant changement de politique"
        )
        self.picking_type_out.wms_swap_approval_required = False
        self._scan(picking, replacement, self.picker)
        counted = self._scan(picking, replacement, self.picker)
        self.assertEqual(sum(counted.mapped("qty_picked")), 20)
        for line in counted.filtered("qty_picked"):
            self.assertEqual(line.wms_issue_report_id, report)
            self.assertEqual(line.wms_swap_approval_state, "approved")
        self.assertEqual(len(report.decision_ids), 1)
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.product_uom_qty, 10)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 10)

    def test_reapprove_same_candidate_after_prior_partial_count(self):
        picking, original, replacement = self._exit(qty=30)
        self._report_wizard(picking, original).action_confirm()
        first = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Première décision pour B"
        )
        prior = self._scan(picking, replacement, self.picker)
        self.assertEqual(prior.qty_picked, 10)
        self.assertEqual(prior.wms_issue_report_id, first)
        self._report_wizard(picking, original).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        latest.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Même B pour le solde de vingt"
        )
        counted = self._scan(picking, replacement, self.picker)
        self.assertEqual(sum(counted.mapped("qty_picked")), 20)
        self.assertEqual(prior.wms_issue_report_id, first)
        self.assertEqual(len(counted.filtered("qty_picked")), 2)
        self.assertEqual(
            (counted.filtered("qty_picked") - prior).wms_issue_report_id,
            latest,
        )

    def test_policy_off_cannot_count_old_audited_line_during_new_photo(self):
        picking, original, replacement = self._exit(qty=20)
        self._report_wizard(picking, original).action_confirm()
        first = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Première décision"
        )
        audited = self._scan(picking, replacement, self.picker)
        self.assertEqual(audited.qty_picked, 10)
        self.assertEqual(audited.wms_issue_report_id, first)
        self._report_wizard(picking, original).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        self.assertFalse(latest.decision_ids)
        self.picking_type_out.wms_swap_approval_required = False
        before = self._stock_state(picking)
        with self.assertRaisesRegex(UserError, "unresolved photo report"):
            audited.with_user(self.picker).write({"qty_picked": 11})
        self.assertEqual(self._stock_state(picking), before)
        latest.with_user(self.coordinator).action_wms_allow_original(
            "Originale utilisable"
        )
        self.assertTrue(self._scan(picking, original, self.picker))

    def test_direct_backorder_keeps_photo_decision_for_alternatives(self):
        picking, original, free = self._exit(qty=20, pallet_count=3)
        replacement, unapproved = free[0], free[1]
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Remplaçante décidée"
        )
        self._scan(picking, replacement, self.picker)
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        backorder.user_id = self.picker
        before = sum(backorder.move_line_ids.mapped("qty_picked"))
        rejected = self._scan_screen(backorder, unapproved, self.picker)
        rejected.wms_swap_reason = "Motif générique insuffisant"
        self.assertFalse(rejected.action_confirm())
        self.assertIn("photo report", rejected.message)
        self.assertEqual(sum(backorder.move_line_ids.mapped("qty_picked")), before)
        approved = self._scan_screen(backorder, replacement, self.picker)
        self.assertFalse(approved.wms_swap_reason)
        self.assertTrue(approved.action_confirm(), approved.message)
        taking = backorder.move_line_ids.filtered(
            lambda line: line.package_id == replacement and line.qty_picked
        )
        self.assertTrue(taking)
        self.assertEqual(taking.wms_issue_report_id, report)

    def test_new_root_photo_blocks_old_intermediate_approval(self):
        picking, original, free = self._exit(qty=20, pallet_count=3)
        first, second = free[0], free[1]
        self._report_wizard(picking, original).action_confirm()
        report_a = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report_a.with_user(self.coordinator).action_wms_approve_replacement(
            first, "Première remplaçante"
        )
        self._scan(picking, first, self.picker)
        self._report_wizard(picking, first).action_confirm()
        report_b = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        report_b.with_user(self.coordinator).action_wms_approve_replacement(
            second, "Deuxième remplaçante"
        )
        self._report_wizard(picking, original).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        self.assertFalse(latest.decision_ids)
        before = self._stock_state(picking)
        screen = self._scan_screen(picking, second, self.picker)
        self.assertFalse(screen.action_confirm())
        self.assertIn("photo report", screen.message)
        self.assertEqual(self._stock_state(picking), before)
        latest.with_user(self.coordinator).action_wms_approve_replacement(
            second, "Nouvelle décision pour l'origine"
        )
        scanned = self._scan(picking, second, self.picker)
        self.assertEqual(scanned.wms_issue_report_id, latest)
        self.assertEqual(len(latest.decision_ids), 1)

    def test_new_root_approval_does_not_replay_old_successor(self):
        picking, original, free = self._exit(qty=20, pallet_count=3)
        first, second = free[0], free[1]
        self._report_wizard(picking, original).action_confirm()
        report_a = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report_a.with_user(self.coordinator).action_wms_approve_replacement(
            first, "Première décision A vers B"
        )
        self._report_wizard(picking, first).action_confirm()
        report_b = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        report_b.with_user(self.coordinator).action_wms_approve_replacement(
            second, "Ancienne décision B vers C"
        )
        self._report_wizard(picking, original).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        latest.with_user(self.coordinator).action_wms_approve_replacement(
            first, "Nouvelle décision A vers B"
        )
        before = self._stock_state(picking)
        stale = self._scan_screen(picking, second, self.picker)
        self.assertFalse(stale.action_confirm())
        self.assertIn("photo report", stale.message)
        self.assertEqual(self._stock_state(picking), before)
        current = self._scan(picking, first, self.picker)
        self.assertEqual(current.filtered("qty_picked").wms_issue_report_id,
                         latest)
        self._report_wizard(picking, first).action_confirm()
        renewed = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        renewed.with_user(self.coordinator).action_wms_approve_replacement(
            second, "Nouvelle décision B vers C"
        )
        accepted = self._scan(picking, second, self.picker)
        self.assertEqual(accepted.filtered("qty_picked").wms_issue_report_id,
                         renewed)

    def test_direct_backorder_keeps_exact_original_before_fifo_spare(self):
        picking, original, free = self._exit(qty=30, pallet_count=3)
        picking.wms_picking_strategy = "fifo"
        replacement, priority_spare = free[0], free[1]
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Palette prioritaire décidée"
        )
        self._scan(picking, replacement, self.picker)
        self.shelf.removal_strategy_id = self.env.ref("stock.removal_fifo")
        priority_spare.quant_ids.in_date = (
            original.quant_ids.in_date - timedelta(days=30)
        )
        self.assertLess(priority_spare.quant_ids.in_date,
                        original.quant_ids.in_date)
        probe = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "wms_picking_strategy": "fifo",
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 20,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        probe.action_confirm()
        probe.action_assign()
        self.assertEqual(probe.move_line_ids.package_id, priority_spare)
        probe.action_cancel()
        self.assertFalse(priority_spare.quant_ids.filtered(
            "reserved_quantity"
        ))
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.product_uom_qty, 20)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 20)
        self.assertFalse(backorder.move_line_ids.filtered(
            lambda line: line.package_id == priority_spare
        ))

    def test_picking_action_done_keeps_authorized_report_reservation(self):
        product = self._make_product("Article action_done", "PIR-DONE")
        original = self._make_pallet(
            product, 30, owner=self.alpha, name="DONE-A"
        ).package_id
        original.quant_ids.owner_id = self.alpha
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PIR-DONE", "", 30, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original)
        replacement = self._make_pallet(
            product, 30, owner=self.alpha, name="DONE-B"
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Remplacement autorisé"
        )
        self._scan(picking, replacement, self.picker)
        report.with_user(self.coordinator).action_wms_authorize_partial(
            "Accord client tracé"
        )
        picking._action_done()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 20)
        self.assertEqual(sum(picking.backorder_ids.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 20)

    def test_approval_wizard_is_available_only_to_the_coordinator(self):
        picking, reserved, free = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        proposal = self.env["wms.pallet.issue.approval.wizard"].with_user(
            self.coordinator
        ).with_context(default_report_id=report.id).default_get([
            "report_id", "replacement_package_id",
        ])
        self.assertEqual(proposal["replacement_package_id"], free.id)
        values = {
            "report_id": report.id,
            "replacement_package_id": free.id,
            "reason": "Palette de remplacement contrôlée",
        }
        with self.assertRaises(AccessError):
            self.env["wms.pallet.issue.approval.wizard"].with_user(
                self.picker
            ).create(values)
        wizard = self.env["wms.pallet.issue.approval.wizard"].with_user(
            self.coordinator
        ).create(values)
        wizard.action_confirm()
        self.assertEqual(
            report.decision_ids[-1].replacement_package_id, free
        )

    def test_unassigned_coordinator_cannot_decide_request_report(self):
        picking, reserved, free = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        request = self._make_request()
        request.user_id = self.coordinator
        picking.wms_outbound_request_id = request
        other = self.env["res.users"].create({
            "name": "Other issue coordinator",
            "login": "issue.other.coordinator",
            "group_ids": [Command.set([
                self.env.ref("stock.group_stock_user").id,
                self.env.ref(
                    "wms_security.group_coordinateur_logistique"
                ).id,
            ])],
        })
        with self.assertRaisesRegex(AccessError, "request handler"):
            report.with_user(other).action_wms_approve_replacement(
                free, "Décision étrangère à la demande"
            )
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Décision du gestionnaire"
        )
        self.assertEqual(len(report.decision_ids), 1)

    def test_refused_report_cannot_gain_a_second_decision(self):
        picking, reserved, free = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_refuse(
            "Palette inutilisable", original_usable=False
        )
        with self.assertRaisesRegex(UserError, "already been decided"):
            report.with_user(self.coordinator).action_wms_approve_replacement(
                free, "Tentative de seconde décision"
            )
        self.assertEqual(len(report.decision_ids), 1)

    def test_direct_alternative_count_needs_report_decision_and_scanner(self):
        picking, reserved, free = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        before = self._stock_state(picking)
        with self.assertRaisesRegex(UserError, "unresolved photo report"):
            self.env["stock.move.line"].with_user(self.picker).create({
                "move_id": picking.move_ids.id,
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "package_id": free.id,
                "quantity": 10,
                "qty_picked": 10,
            })
        self.assertEqual(self._stock_state(picking), before)
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Remplacement contrôlé"
        )
        with self.assertRaisesRegex(UserError, "unresolved photo report"):
            self.env["stock.move.line"].with_user(self.picker).create({
                "move_id": picking.move_ids.id,
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "package_id": free.id,
                "quantity": 10,
                "qty_picked": 10,
            })
        self.assertEqual(self._stock_state(picking), before)

    def test_decision_precedes_physical_return_but_scan_waits_for_proof(self):
        picking, reserved, free = self._exit()
        wizard = self._report_wizard(picking, reserved)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Remplacement confirmé avant retour"
        )
        screen = self._scan_screen(picking, free, self.picker)
        screen.wms_swap_reason = "Palette inaccessible"
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            screen.action_confirm()
        self.assertFalse(picking.move_line_ids.filtered("qty_picked"))

    def test_two_replacements_before_count_keep_only_latest_candidate(self):
        picking, reserved, free = self._exit(pallet_count=3)
        first, second = free[0], free[1]
        self._report_wizard(picking, reserved).action_confirm()
        first_report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first_report.with_user(self.coordinator).action_wms_approve_replacement(
            first, "Premier remplacement"
        )
        self._report_wizard(picking, first).action_confirm()
        second_report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        second_report.with_user(self.coordinator).action_wms_approve_replacement(
            second, "Second remplacement"
        )
        line = self._scan(
            picking, second, self.picker, reason="Seconde palette endommagée"
        )
        self.assertEqual(line.wms_issue_report_id, second_report)
        self.assertEqual(line.wms_swap_approval_state, "approved")
        self.assertEqual(first_report.decision_ids[-1].replacement_package_id, first)

    def test_replacement_cannot_cycle_to_an_earlier_candidate(self):
        picking, reserved, free = self._exit(pallet_count=3)
        first, second = free[0], free[1]
        for planned, replacement in ((reserved, first), (first, second)):
            self._report_wizard(picking, planned).action_confirm()
            report = self.env["wms.pallet.issue.report"].search([
                ("picking_id", "=", picking.id),
            ], order="id desc", limit=1)
            report.with_user(self.coordinator).action_wms_approve_replacement(
                replacement, "Remplacement contrôlé"
            )
        self._report_wizard(picking, second).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        with self.assertRaisesRegex(UserError, "earlier pallet"):
            report.with_user(self.coordinator).action_wms_approve_replacement(
                first, "Retour cyclique"
            )
        self.assertFalse(report.decision_ids)
        self.assertEqual(report._wms_active_chain(picking, reserved)[0], second)

    def test_reported_reservation_cannot_be_reparented_to_other_exit(self):
        picking, reserved, _free = self._exit()
        line = picking.move_line_ids.filtered(
            lambda candidate: candidate.package_id == reserved
        )
        line.location_id.barcode = "ISSUE-REPAR-POS"
        wizard = self._report_wizard(picking, reserved)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        elsewhere = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        before = self._stock_state(picking)
        for vals in (
            {"move_id": elsewhere.move_ids.id, "picking_id": elsewhere.id},
            {"picking_id": elsewhere.id},
        ):
            with self.subTest(vals=vals), self.assertRaisesRegex(
                UserError, "Scan the original pallet"
            ):
                line.with_user(self.picker).write(vals)
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            line.move_id.with_user(self.picker).write({
                "picking_id": elsewhere.id
            })
        self.assertEqual((line.picking_id, line.move_id.picking_id),
                         (picking, picking))
        self.assertEqual(self._stock_state(picking), before)

    def test_return_scan_precedes_release_of_unpicked_reservation(self):
        picking, reserved, _other = self._exit()
        original_line = picking.move_line_ids.filtered(
            lambda line: line.package_id == reserved
        )
        original_line.location_id.barcode = "ISSUE-ORIGINAL-POS"
        wizard = self._report_wizard(picking, reserved)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        before = self._stock_state(picking)
        with self.assertRaises(UserError):
            original_line.write({"quantity": 0})
        with self.assertRaises(UserError):
            original_line.write({"location_id": self.shelf.id})
        self.assertEqual(self._stock_state(picking), before)
        report.with_user(self.picker).action_wms_record_return_scan(
            reserved.name, "ISSUE-ORIGINAL-POS"
        )
        self.assertTrue(report.return_proved_at)
        self.assertEqual(report.return_proved_by_id, self.picker)
        with self.assertRaisesRegex(UserError, "Decide the pallet issue"):
            original_line.write({"quantity": 0})
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")

    def test_return_proof_ignores_another_exit_reserving_free_stock(self):
        picking, reserved, free = self._exit(qty=10)
        original = picking.move_line_ids.filtered(
            lambda line: line.package_id == reserved
        )
        original.location_id.barcode = "ISSUE-SHARED-POS"
        wizard = self._report_wizard(picking, reserved)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        reserved_before = sum(reserved.quant_ids.mapped("reserved_quantity"))
        other = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 10,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        other.action_confirm()
        self.assertEqual(other.move_line_ids.package_id, reserved)
        self.assertEqual(
            sum(reserved.quant_ids.mapped("reserved_quantity")),
            reserved_before + 10,
        )
        live = report._wms_stock_snapshot(reserved)
        self.assertNotEqual(live, report.original_stock_snapshot)
        self.assertEqual(
            [row[:-1] for row in live],
            [row[:-1] for row in report.original_stock_snapshot],
        )
        self.assertTrue(report.with_user(self.picker).action_wms_record_return_scan(
            reserved.name, "ISSUE-SHARED-POS"
        ))
        self.assertTrue(report.return_proved_at)
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Réservation tierce sans déplacement"
        )
        self.assertEqual(report.decision_ids.replacement_package_id, free)

    def test_unresolved_report_keeps_reservation_when_quantity_is_zeroed(self):
        picking, reserved, _free = self._exit()
        self._report_wizard(picking, reserved).action_confirm()
        line = picking.move_line_ids.filtered(
            lambda candidate: candidate.package_id == reserved
        )
        before = self._stock_state(picking)
        with self.assertRaisesRegex(UserError, "Decide the pallet issue"):
            line.write({"quantity": 0})
        self.assertEqual(self._stock_state(picking), before)

    def test_second_replacement_waits_for_intermediate_return(self):
        picking, reserved, free = self._exit(pallet_count=3)
        first, second = free[0], free[1]
        self._report_wizard(picking, reserved).action_confirm()
        report_a = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report_a.with_user(self.coordinator).action_wms_approve_replacement(
            first, "Première substitution"
        )
        first.quant_ids.location_id.barcode = "ISSUE-INTERMEDIATE-POS"
        wizard = self._report_wizard(picking, first)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        report_b = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        report_b.with_user(self.coordinator).action_wms_approve_replacement(
            second, "Seconde substitution"
        )
        screen = self._scan_screen(picking, second, self.picker)
        screen.wms_swap_reason = "Palette intermédiaire endommagée"
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            screen.action_confirm()
        self.assertFalse(picking.move_line_ids.filtered("qty_picked"))
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            picking.action_cancel()
        report_b.with_user(self.picker).action_wms_record_return_scan(
            first.name, "ISSUE-INTERMEDIATE-POS"
        )
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")

    def test_new_report_cannot_hide_earlier_unproved_return(self):
        picking, reserved, free = self._exit()
        original_line = picking.move_line_ids.filtered(
            lambda line: line.package_id == reserved
        )
        original_line.location_id.barcode = "ISSUE-ORIGINAL-POS"
        wizard = self._report_wizard(picking, reserved)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        first = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Nouvelle palette prévue"
        )
        self._report_wizard(picking, reserved).action_confirm()
        before = self._stock_state(picking)
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            original_line.write({"quantity": 0})
        self.assertEqual(self._stock_state(picking), before)
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            picking.action_cancel()
        first.with_user(self.picker).action_wms_record_return_scan(
            reserved.name, "ISSUE-ORIGINAL-POS"
        )
        with self.assertRaisesRegex(UserError, "Decide the pallet issue"):
            original_line.write({"quantity": 0})
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")

    def test_original_allowed_cannot_hide_intermediate_return(self):
        picking, original, replacement = self._exit(qty=30)
        self._report_wizard(picking, original).action_confirm()
        first = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Première substitution"
        )
        replacement.quant_ids.location_id.barcode = "ISSUE-RETURN-B-POS"
        wizard = self._report_wizard(picking, replacement)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        intermediate = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        self.assertEqual(intermediate.root_package_id, original)
        self._report_wizard(picking, original).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        latest.with_user(self.coordinator).action_wms_allow_original(
            "Originale vérifiée utilisable"
        )
        before = self._stock_state(picking)
        blocked = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.picker
        ).browse(picking.with_user(self.picker).action_barcode_scan()["res_id"])
        blocked._barcode_scanned = original.name
        blocked._on_barcode_scanned()
        blocked.dummy_on_barcode_scanned()
        if blocked.package_id == original:
            self.assertFalse(blocked.action_confirm())
        self.assertEqual(self._stock_state(picking), before)
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            picking.button_validate()
        self.assertEqual(picking.state, "assigned")
        self.assertEqual(self._stock_state(picking), before)
        # Model a line counted before this guard existed. The temporary stub
        # affects only setup; the real native validation runs without it.
        with patch.object(type(intermediate), "_wms_blocks_package",
                          return_value=False):
            counted = self.env["wiz.stock.barcodes.read.picking"].with_user(
                self.picker
            ).browse(picking.with_user(
                self.picker
            ).action_barcode_scan()["res_id"])
            counted._barcode_scanned = original.name
            counted._on_barcode_scanned()
            counted.dummy_on_barcode_scanned()
            if counted.package_id == original:
                counted.product_qty = 30
                self.assertTrue(counted.action_confirm(), counted.message)
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("qty_picked")), 30)
        before_validation = self._stock_state(picking)
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            picking.button_validate()
        self.assertEqual(picking.state, "assigned")
        self.assertEqual(self._stock_state(picking), before_validation)
        self.assertFalse(intermediate.return_proved_at)
        intermediate.with_user(self.picker).action_wms_record_return_scan(
            replacement.name, "ISSUE-RETURN-B-POS"
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.backorder_ids)

    def test_change_of_operation_type_keeps_return_proof_due(self):
        picking, reserved, _free = self._exit()
        picking.move_line_ids.location_id.barcode = "ISSUE-TYPE-POS"
        wizard = self._report_wizard(picking, reserved)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            picking.picking_type_id = self.env.ref("stock.picking_type_internal")
        self.assertEqual(picking.picking_type_id, self.picking_type_out)
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            picking.action_cancel()
        self.assertEqual(picking.state, "assigned")
        report.with_user(self.picker).action_wms_record_return_scan(
            reserved.name, "ISSUE-TYPE-POS"
        )
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")

    def test_new_photo_blocks_further_count_on_old_replacement(self):
        picking, reserved, free = self._exit(qty=20)
        self._report_wizard(picking, reserved).action_confirm()
        first = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Première décision"
        )
        replacement = self._scan(
            picking, free, self.picker, reason="Palette A inaccessible"
        )
        self.assertEqual(len(replacement), 1)
        before = replacement.qty_picked
        self._report_wizard(picking, reserved).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        self.assertNotIn(free, latest.other_planned_package_ids)
        with self.assertRaisesRegex(UserError, "unresolved photo report"):
            replacement.with_user(self.picker).write({
                "qty_picked": before + 1
            })
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.picker
        ).browse(picking.with_user(self.picker).action_barcode_scan()["res_id"])
        screen.product_id = self.product
        screen.package_id = free
        self.assertFalse(screen._wms_issue_scan_decision()[0])
        self.assertEqual(replacement.qty_picked, before)

    def test_parent_photo_approval_scans_on_authorized_backorder(self):
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PA-082", "", 60, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        reported = picking.move_line_ids.sorted(
            key=lambda line: -line.quantity
        )[0].package_id
        other = picking.move_line_ids.package_id - reported
        replacement = (
            self.env["stock.package"].browse(
                [p.package_id.id for p in self.alpha_pallets_a]
            ) - picking.move_line_ids.package_id
        )[:1]
        self.assertTrue(replacement)
        self._report_wizard(picking, reported).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Palette de reliquat approuvée"
        )
        self._scan(picking, other, self.picker)
        report.with_user(self.coordinator).action_wms_authorize_partial(
            "Accord client pour les dix cartons"
        )
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        backorder.user_id = self.picker
        self.assertEqual(
            backorder.move_line_ids.filtered(
                lambda line: line.package_id == reported
            ).quantity_product_uom,
            report.planned_qty,
        )
        scanned = self._scan(
            backorder, replacement, self.picker,
            reason="Palette d'origine signalée",
        )
        self.assertEqual(scanned.wms_issue_report_id, report)
        self.assertEqual(scanned.wms_swap_approval_state, "approved")
        self.assertEqual(len(report.decision_ids), 1)

    def test_shared_candidate_count_credits_only_its_report_root(self):
        product = self._make_product("Article deux racines", "PIR-ROOTS")
        first_root = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="ROOTS-A",
        ).package_id
        second_root = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="ROOTS-D",
        ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="ROOTS-B",
        ).package_id
        for package in first_root | second_root | replacement:
            package.quant_ids.owner_id = self.alpha
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PIR-ROOTS", "", 20, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id,
                         first_root | second_root)
        reports = self.env["wms.pallet.issue.report"]
        for root in first_root | second_root:
            self._report_wizard(picking, root).action_confirm()
            report = reports.search([
                ("picking_id", "=", picking.id),
                ("planned_package_id", "=", root.id),
            ])
            report.with_user(self.coordinator).action_wms_approve_replacement(
                replacement, "Même remplaçante pour deux palettes prévues"
            )
        counted = self._scan(picking, replacement, self.picker)
        self.assertEqual(sum(counted.mapped("qty_picked")), 10)
        credited = counted.filtered("qty_picked").wms_issue_report_id
        unpaid = reports.search([
            ("picking_id", "=", picking.id),
        ]) - credited
        self.assertEqual(len(unpaid), 1)
        self.assertFalse(credited._wms_issue_short_on(picking))
        self.assertTrue(unpaid._wms_issue_short_on(picking))
        before = [
            (line.id, line.quantity, line.qty_picked, line.package_id.id)
            for line in picking.move_line_ids.sorted("id")
        ]
        with self.assertRaisesRegex(UserError, "customer's authorization"):
            picking.button_validate()
        self.assertEqual(picking.state, "assigned")
        self.assertEqual([
            (line.id, line.quantity, line.qty_picked, line.package_id.id)
            for line in picking.move_line_ids.sorted("id")
        ], before)
        unpaid.with_user(self.coordinator).action_wms_authorize_partial(
            "Accord client pour la palette encore due"
        )
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.product_uom_qty, 10)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == unpaid.root_package_id
        ).mapped("quantity_product_uom")), 10)
        self.assertEqual(picking.state, "done")
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda line: line.wms_issue_report_id == credited
            and line.package_id == replacement
        ).mapped("quantity_product_uom")), 10)
        backorder.user_id = self.picker
        candidate_quant = replacement.quant_ids
        self.assertEqual(len(candidate_quant), 1)
        self.assertEqual(candidate_quant.quantity, 20)
        self.env["stock.quant"]._update_available_quantity(
            product, candidate_quant.location_id, -1,
            lot_id=candidate_quant.lot_id, package_id=replacement,
            owner_id=candidate_quant.owner_id,
        )
        before_rejected = [
            (line.id, line.quantity, line.qty_picked, line.package_id.id)
            for line in backorder.move_line_ids.sorted("id")
        ]
        changed = self._scan_screen(backorder, replacement, self.picker)
        self.assertFalse(changed.action_confirm())
        self.assertIn("approved replacement pallet changed", changed.message)
        self.assertEqual([
            (line.id, line.quantity, line.qty_picked, line.package_id.id)
            for line in backorder.move_line_ids.sorted("id")
        ], before_rejected)
        self.env["stock.quant"]._update_available_quantity(
            product, candidate_quant.location_id, 1,
            lot_id=candidate_quant.lot_id, package_id=replacement,
            owner_id=candidate_quant.owner_id,
        )
        residual = self._scan(backorder, replacement, self.picker)
        self.assertEqual(sum(residual.mapped("qty_picked")), 10)
        self.assertEqual(residual.filtered("qty_picked").wms_issue_report_id,
                         unpaid)
        backorder.button_validate()
        self.assertEqual(backorder.state, "done")

    def test_independently_planned_pallet_cannot_replace_another_root(self):
        product = self._make_product("Article deux palettes", "PIR-PLANNED")
        self.product = product
        original = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="PLANNED-A",
        ).package_id
        planned = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="PLANNED-D",
        ).package_id
        free = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="PLANNED-B",
        ).package_id
        for package in original | planned | free:
            package.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 20,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original | planned)
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        before = self._stock_state(picking)
        with self.assertRaisesRegex(UserError, "already planned"):
            report.with_user(self.coordinator).action_wms_approve_replacement(
                planned, "Palette D déjà prévue pour son propre carton"
            )
        self.assertFalse(report.decision_ids)
        self.assertEqual(self._stock_state(picking), before)
        planned_lines = self._scan(picking, planned, self.picker)
        self.assertEqual(sum(planned_lines.mapped("qty_picked")), 10)
        self.assertFalse(planned_lines.wms_issue_report_id)
        report.with_user(self.coordinator).action_wms_approve_replacement(
            free, "Palette B disponible pour A"
        )
        replacement_lines = self._scan(picking, free, self.picker)
        self.assertEqual(sum(replacement_lines.mapped("qty_picked")), 10)
        self.assertEqual(replacement_lines.filtered("qty_picked").wms_issue_report_id,
                         report)
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def test_shared_candidate_second_scan_uses_other_root(self):
        product = self._make_product("Article B partagé", "PIR-SHARED")
        first_root = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="SHARED-A",
        ).package_id
        second_root = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="SHARED-D",
        ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="SHARED-B",
        ).package_id
        for package in first_root | second_root | replacement:
            package.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 20,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id,
                         first_root | second_root)
        reports = self.env["wms.pallet.issue.report"]
        for root in first_root | second_root:
            self._report_wizard(picking, root).action_confirm()
            report = reports.search([
                ("picking_id", "=", picking.id),
                ("planned_package_id", "=", root.id),
            ])
            report.with_user(self.coordinator).action_wms_approve_replacement(
                replacement, "B approuvée pour chaque racine"
            )
        quants = (first_root | second_root | replacement).quant_ids
        before_quants = [
            (quant.id, quant.quantity, quant.reserved_quantity)
            for quant in quants.sorted("id")
        ]
        before_lines = [
            (line.id, line.quantity, line.qty_picked, line.package_id.id)
            for line in picking.move_line_ids.sorted("id")
        ]
        before_report_ids = reports.search([
            ("picking_id", "=", picking.id),
        ]).ids
        # The approval of both origins remains independently scannable.
        self.assertEqual(reports.search([
            ("picking_id", "=", picking.id),
        ]).ids, before_report_ids)
        self.assertEqual([
            (quant.id, quant.quantity, quant.reserved_quantity)
            for quant in quants.sorted("id")
        ], before_quants)
        self.assertEqual([
            (line.id, line.quantity, line.qty_picked, line.package_id.id)
            for line in picking.move_line_ids.sorted("id")
        ], before_lines)
        oversized = self._scan_screen(picking, replacement, self.picker)
        oversized.product_qty = 20
        self.assertFalse(oversized.action_confirm())
        self.assertIn("10", oversized.message)
        self.assertIn("scan the pallet again", oversized.message)
        self.assertEqual([
            (quant.id, quant.quantity, quant.reserved_quantity)
            for quant in quants.sorted("id")
        ], before_quants)
        self.assertEqual([
            (line.id, line.quantity, line.qty_picked, line.package_id.id)
            for line in picking.move_line_ids.sorted("id")
        ], before_lines)
        first_scan = self._scan(picking, replacement, self.picker)
        first_line = first_scan.filtered("qty_picked")
        self.assertEqual(len(first_line), 1)
        self.assertEqual(first_line.qty_picked, 10)
        first_report = first_line.wms_issue_report_id
        selected, _decision, governed = self.env[
            "wms.pallet.issue.report"
        ].sudo()._wms_approved_for_scan(
            picking, picking.move_ids, replacement
        )
        self.assertTrue(governed)
        self.assertNotEqual(selected, first_report)
        self.assertEqual(selected.root_package_id,
                         (first_root | second_root) - first_report.root_package_id)
        second_scan = self._scan(picking, replacement, self.picker)
        counted = second_scan.filtered("qty_picked")
        self.assertEqual(len(counted), 2)
        self.assertEqual(sum(counted.mapped("qty_picked")), 20)
        self.assertEqual(first_line.wms_issue_report_id, first_report)
        self.assertEqual(set(counted.wms_issue_report_id.ids), set(reports.search([
            ("picking_id", "=", picking.id),
        ]).ids))
        self.assertEqual(set(counted.wms_issue_report_id.root_package_id.ids),
                         set((first_root | second_root).ids))
        audit_before = [
            (
                line.id, line.package_id.id, line.quantity,
                line.qty_picked, line.wms_issue_report_id.id,
                line.wms_swap_approval_state, line.barcode_scanned,
                line.barcode_scan_state,
            )
            for line in picking.move_line_ids.sorted("id")
        ]
        stock_before = [
            (quant.id, quant.quantity, quant.reserved_quantity)
            for quant in quants.sorted("id")
        ]
        report_ids = reports.search([
            ("picking_id", "=", picking.id),
        ]).ids
        # Re-reporting and decisions are covered by the separate test below.
        self.assertEqual(reports.search([
            ("picking_id", "=", picking.id),
        ]).ids, report_ids)
        self.assertEqual([
            (
                line.id, line.package_id.id, line.quantity,
                line.qty_picked, line.wms_issue_report_id.id,
                line.wms_swap_approval_state, line.barcode_scanned,
                line.barcode_scan_state,
            )
            for line in picking.move_line_ids.sorted("id")
        ], audit_before)
        self.assertEqual([
            (quant.id, quant.quantity, quant.reserved_quantity)
            for quant in quants.sorted("id")
        ], stock_before)
        self.assertEqual(picking.state, "assigned")
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.backorder_ids)

    def test_shared_replacement_report_keeps_two_root_decisions(self):
        product = self._make_product("Shared report", "PIR-REREPORT")
        roots = self.env["stock.package"]
        for name, day in (("A", 1), ("D", 2)):
            roots |= self._make_pallet(
                product, 10, owner=self.alpha,
                expiry_date=date(2027, 1, day), name="REREPORT-%s" % name,
            ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="REREPORT-B",
        ).package_id
        successor = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 4), name="REREPORT-C",
        ).package_id
        for package in roots | replacement | successor:
            package.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 20,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reports = self.env["wms.pallet.issue.report"]
        for root in roots:
            self._report_wizard(picking, root).action_confirm()
            reports.search([
                ("picking_id", "=", picking.id),
                ("planned_package_id", "=", root.id),
            ]).with_user(self.coordinator).action_wms_approve_replacement(
                replacement, "B assigned to this root"
            )
        self._scan(picking, replacement, self.picker)
        self._scan(picking, replacement, self.picker)
        replacement.quant_ids.location_id.barcode = "REREPORT-B-POS"
        wizard = self._report_wizard(picking, replacement)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        shared = reports.search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", replacement.id),
        ])
        self.assertEqual(shared.root_package_id, roots)
        self.assertEqual(sorted(shared.mapped("planned_qty")), [10, 10])
        self.assertEqual(len(set(shared.mapped("source_wizard_id"))), 1)
        wizard.action_confirm()
        self.assertEqual(reports.search([
            ("source_wizard_id", "=", wizard.id),
        ]), shared)
        self.assertFalse(picking.move_line_ids.filtered(
            lambda line: line.package_id == replacement and line.qty_picked
        ))
        shared[0].with_user(self.coordinator).action_wms_approve_replacement(
            successor, "C for first root"
        )
        shared[1].with_user(self.coordinator).action_wms_approve_replacement(
            successor, "C for second root"
        )
        with self.assertRaisesRegex(UserError, "reserved position"):
            picking.button_validate()
        location = replacement.quant_ids.location_id
        shared[0].with_user(self.picker).action_wms_record_return_scan(
            replacement.name, location.barcode
        )
        self.assertEqual(len(shared.filtered("return_proved_at")), 2)
        self.assertTrue(reports._wms_blocks_package(picking, replacement))
        self._scan(picking, successor, self.picker)
        counted_before_retry = sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == successor
        ).mapped("qty_picked"))
        wizard.action_confirm()
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == successor
        ).mapped("qty_picked")), counted_before_retry)
        self._scan(picking, successor, self.picker)
        counted = picking.move_line_ids.filtered(
            lambda line: line.package_id == successor and line.qty_picked
        )
        self.assertEqual(set(counted.wms_issue_report_id.root_package_id.ids),
                         set(roots.ids))
        self.assertEqual(sum(counted.mapped("qty_picked")), 20)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.backorder_ids)

    def _assert_shared_rereport_mixed_decisions(self, inverse=False):
        product = self._make_product("Mixed shared report", "PIR-MIXED")
        roots = self.env["stock.package"]
        for name, day in (("A", 1), ("D", 2)):
            roots |= self._make_pallet(
                product, 10, owner=self.alpha,
                expiry_date=date(2027, 1, day), name="MIXED-%s" % name,
            ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="MIXED-B",
        ).package_id
        successor = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 4), name="MIXED-C",
        ).package_id
        for package in roots | replacement | successor:
            package.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 20,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reports = self.env["wms.pallet.issue.report"]
        for root in roots:
            self._report_wizard(picking, root).action_confirm()
            reports.search([
                ("picking_id", "=", picking.id),
                ("planned_package_id", "=", root.id),
            ]).with_user(self.coordinator).action_wms_approve_replacement(
                replacement, "B for this root"
            )
        self._scan(picking, replacement, self.picker)
        self._scan(picking, replacement, self.picker)
        wizard = self._report_wizard(picking, replacement)
        wizard.action_confirm()
        shared = reports.search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", replacement.id),
        ], order="id")
        self.assertEqual(shared.root_package_id, roots)
        c_root, b_root = (roots[0], roots[1]) if inverse else (
            roots[1], roots[0]
        )
        shared.filtered(
            lambda report: report.root_package_id == c_root
        ).with_user(self.coordinator).action_wms_approve_replacement(
            successor, "C for this root"
        )
        self.assertTrue(reports._wms_blocks_package(picking, replacement))
        with self.assertRaisesRegex(UserError, "pending photo report"):
            self._report_wizard(picking, replacement).action_confirm()
        shared.filtered(
            lambda report: report.root_package_id == b_root
        ).with_user(self.coordinator).action_wms_allow_original(
            "B is usable for this root"
        )
        self.assertFalse(reports._wms_blocks_package(picking, replacement))
        stale = picking.move_line_ids.filtered(
            lambda line: line.package_id == replacement
            and line.wms_issue_report_id.root_package_id == c_root
        )
        self.assertEqual(len(stale), 1)
        self.assertGreater(stale.quantity, 0)
        with self.assertRaises(UserError):
            stale.with_user(self.picker).write({"qty_picked": 10})
        self.assertFalse(stale.qty_picked)
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.picker
        ).browse(picking.with_user(self.picker).action_barcode_scan()["res_id"])
        card = screen.todo_line_ids.filtered(
            lambda candidate: stale in candidate.line_ids
        )
        self.assertEqual(len(card), 1)
        with self.assertRaises(UserError):
            card.with_user(self.coordinator).action_todo_next()
        self.assertFalse(stale.qty_picked or stale.barcode_scanned)
        counted_b = self._scan(picking, replacement, self.picker).filtered(
            "qty_picked"
        )
        self.assertEqual(len(counted_b), 1)
        self.assertEqual(counted_b.wms_issue_report_id.root_package_id, b_root)
        counted_c = self._scan(picking, successor, self.picker).filtered(
            "qty_picked"
        )
        self.assertEqual(len(counted_c), 1)
        self.assertEqual(counted_c.wms_issue_report_id.root_package_id, c_root)
        next_wizard = self._report_wizard(picking, replacement)
        next_wizard.action_confirm()
        next_reports = reports.search([
            ("source_wizard_id", "=", next_wizard.id),
        ])
        self.assertEqual(next_reports.root_package_id, b_root)
        self.assertEqual(next_reports.planned_qty, 10)
        self.assertEqual(stale.wms_issue_report_id.root_package_id, c_root)

    def test_shared_rereport_mixed_decisions_keep_each_root_scannable(self):
        self._assert_shared_rereport_mixed_decisions()

    def test_shared_rereport_inverse_decisions_keep_b_and_c_distinct(self):
        self._assert_shared_rereport_mixed_decisions(inverse=True)

    def test_shared_uncounted_candidate_on_two_moves_cannot_be_reported(self):
        product = self._make_product("Article deux mouvements", "PIR-2MOVES")
        roots = self.env["stock.package"]
        for name, day in (("A", 1), ("D", 2)):
            roots |= self._make_pallet(
                product, 10, owner=self.alpha,
                expiry_date=date(2027, 1, day), name="2MOVES-%s" % name,
            ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="2MOVES-B",
        ).package_id
        for package in roots | replacement:
            package.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 10,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "description_picking": "A distinct",
            }), Command.create({
                "product_id": product.id,
                "product_uom_qty": 10,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "description_picking": "D distinct",
            })],
        })
        picking.action_confirm()
        self.assertEqual(len(picking.move_ids), 2)
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, roots)
        reports = self.env["wms.pallet.issue.report"]
        for root in roots:
            self._report_wizard(picking, root).action_confirm()
            report = reports.search([
                ("picking_id", "=", picking.id),
                ("planned_package_id", "=", root.id),
            ])
            report.with_user(self.coordinator).action_wms_approve_replacement(
                replacement, "B approuvée pour ce mouvement"
            )
        before = [
            (line.id, line.move_id.id, line.package_id.id,
             line.quantity, line.qty_picked, line.wms_issue_report_id.id,
             line.barcode_scanned, line.barcode_scan_state)
            for line in picking.move_line_ids.sorted("id")
        ]
        before_reports = reports.search([
            ("picking_id", "=", picking.id),
        ])
        before_decisions = before_reports.decision_ids
        before_messages = picking.message_ids
        quants = (roots | replacement).quant_ids
        before_quants = [
            (quant.id, quant.quantity, quant.reserved_quantity)
            for quant in quants.sorted("id")
        ]
        wizard = self._report_wizard(picking, replacement)
        with self.assertRaisesRegex(UserError, "multiple delivery moves"):
            wizard.action_confirm()
        self.assertEqual(reports.search([
            ("picking_id", "=", picking.id),
        ]), before_reports)
        self.assertEqual(before_reports.decision_ids, before_decisions)
        self.assertEqual(picking.message_ids, before_messages)
        self.assertEqual(reports.search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", replacement.id),
        ]), reports)
        self.assertEqual([
            (line.id, line.move_id.id, line.package_id.id,
             line.quantity, line.qty_picked, line.wms_issue_report_id.id,
             line.barcode_scanned, line.barcode_scan_state)
            for line in picking.move_line_ids.sorted("id")
        ], before)
        self.assertEqual([
            (quant.id, quant.quantity, quant.reserved_quantity)
            for quant in quants.sorted("id")
        ], before_quants)

    def test_child_report_credits_inherited_replacement_count(self):
        product = self._make_product("Article reliquat signalé", "PIR-CHILD")
        original = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="CHILD-A",
        ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="CHILD-B",
        ).package_id
        for package in original | replacement:
            package.quant_ids.owner_id = self.alpha
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PIR-CHILD", "", 30, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original)
        self._report_wizard(picking, original).action_confirm()
        first = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        first.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Remplaçante du bon parent"
        )
        self.assertEqual(sum(self._scan(
            picking, replacement, self.picker
        ).mapped("qty_picked")), 10)
        first.with_user(self.coordinator).action_wms_authorize_partial(
            "Accord client pour vingt cartons"
        )
        picking.button_validate()
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        self.assertEqual(child.move_ids.product_uom_qty, 20)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 20)
        child.user_id = self.picker
        inherited = self._scan(child, replacement, self.picker)
        self.assertEqual(sum(inherited.mapped("qty_picked")), 10)
        self.assertEqual(inherited.filtered("qty_picked").wms_issue_report_id,
                         first)
        self._report_wizard(child, original).action_confirm()
        latest = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", child.id),
        ], order="id desc", limit=1)
        latest.with_user(self.coordinator).action_wms_allow_original(
            "Originale du reliquat utilisable"
        )
        for report in first | latest:
            report.with_user(self.coordinator).action_wms_authorize_partial(
                "Accord client pour les dix cartons restants", picking=child
            )
        child.button_validate()
        grandchild = child.backorder_ids
        self.assertEqual(len(grandchild), 1)
        self.assertEqual(grandchild.move_ids.product_uom_qty, 10)
        self.assertEqual(sum(grandchild.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 10)

    def test_partly_counted_replacement_leaves_only_exact_root_remainder(self):
        product = self._make_product("Article issue partiel", "PIR-PART")
        original = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="PART-A",
        ).package_id
        other = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="PART-C",
        ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="PART-B",
        ).package_id
        for package in original | other | replacement:
            package.quant_ids.owner_id = self.alpha
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PIR-PART", "", 40, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original | other)
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Remplacement partiellement prêt"
        )
        scanned = self._scan(
            picking, replacement, self.picker,
            reason="Palette d'origine signalée",
        )
        self.assertEqual(scanned.qty_picked, 10)
        self._scan(picking, other, self.picker)
        report.with_user(self.coordinator).action_wms_authorize_partial(
            "Accord client pour vingt cartons"
        )
        reserved_line = picking.move_line_ids.filtered(
            lambda line: line.package_id == original
        )
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.picker
        ).browse(picking.with_user(self.picker).action_barcode_scan()["res_id"])
        card = screen.todo_line_ids.filtered(
            lambda candidate: original in candidate.line_ids.package_id
            and candidate.qty_done_rest > 0
        )
        self.assertEqual(len(card), 1)
        card.with_context(
            barcode_backorder_action="create_backorder"
        ).action_todo_next()
        self.assertEqual(picking.move_ids.barcode_backorder_action,
                         "create_backorder")
        self.assertFalse(reserved_line.filtered("barcode_scanned"))
        self.assertFalse(reserved_line.filtered(
            lambda line: line.barcode_scan_state == "done_forced"
        ))
        before = (
            reserved_line.quantity,
            sum(original.quant_ids.mapped("reserved_quantity")),
        )
        with self.assertRaisesRegex(UserError, "Validate the delivery"):
            reserved_line.with_user(self.picker).write({"quantity": 0})
        with self.assertRaisesRegex(UserError, "Validate the delivery"):
            picking.move_ids._action_done()
        self.assertEqual(
            (
                reserved_line.quantity,
                sum(original.quant_ids.mapped("reserved_quantity")),
            ), before,
        )
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        move = backorder.move_ids
        self.assertEqual(move.product_uom_qty, 20)
        retained = move.move_line_ids.filtered(
            lambda line: line.package_id == original
        )
        self.assertEqual(sum(retained.mapped("quantity_product_uom")), 20)
        self.assertEqual(
            sum(move.move_line_ids.mapped("quantity_product_uom")), 20
        )
        backorder.user_id = self.picker
        scan = self._scan_screen(backorder, replacement, self.picker)
        self.assertFalse(scan.wms_swap_reason)
        scan.product_qty = 20
        self.assertTrue(scan.action_confirm(), scan.message)
        self.assertEqual(backorder.move_line_ids.filtered(
            lambda line: line.package_id == replacement
        ).wms_issue_report_id, report)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == replacement
        ).mapped("qty_picked")), 20)
        self.assertEqual(backorder.move_ids._wms_covered_qty(), 20)
        self.assertFalse(report._wms_issue_short_on(backorder))
        self.assertFalse(report.authorization_ids.filtered(
            lambda auth: auth.picking_id == backorder
        ))
        backorder.button_validate()
        self.assertEqual(backorder.state, "done")
        self.assertEqual(len(report.decision_ids), 1)

    def test_direct_move_restricted_lot_blocks_wrong_replacement(self):
        product = self._make_product("Article lot direct", "PIR-LOT")
        product.tracking = "lot"
        lot_a, lot_b = self.env["stock.lot"].create([
            {"name": "PIR-LOT-A", "product_id": product.id},
            {"name": "PIR-LOT-B", "product_id": product.id},
        ])
        planned = self._make_pallet(
            product, 20, owner=self.alpha, lot=lot_a, name="LOT-A"
        ).package_id
        alternative = self._make_pallet(
            product, 20, owner=self.alpha, lot=lot_b, name="LOT-B"
        ).package_id
        for package in planned | alternative:
            package.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 20,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "restrict_lot_id": lot_a.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reserved_package = picking.move_line_ids.package_id
        self.assertEqual(reserved_package, planned)
        self.assertEqual(picking.move_line_ids.lot_id, lot_a)
        self.assertNotEqual(
            alternative.quant_ids.lot_id, picking.move_ids.restrict_lot_id
        )
        same_lot = self._make_pallet(
            product, 20, owner=self.alpha, lot=lot_a, name="LOT-A-ALT"
        ).package_id
        same_lot.quant_ids.owner_id = self.alpha
        self._report_wizard(picking, reserved_package).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        with self.assertRaisesRegex(UserError, "wrong lot"):
            report.with_user(self.coordinator).action_wms_approve_replacement(
                alternative, "Lot différent"
            )
        self.assertFalse(report.decision_ids)
        report.with_user(self.coordinator).action_wms_approve_replacement(
            same_lot, "Même lot vérifié"
        )
        picking.move_ids.restrict_lot_id = lot_b
        refused = self._scan_screen(picking, same_lot, self.picker)
        with self.assertRaisesRegex(UserError, "wrong lot"):
            refused.action_confirm()
        picking.move_ids.restrict_lot_id = lot_a
        scanned = self._scan_screen(picking, same_lot, self.picker)
        self.assertTrue(scanned.action_confirm(), scanned.message)
        taking = picking.move_line_ids.filtered(
            lambda line: line.package_id == same_lot and line.qty_picked
        )
        self.assertTrue(taking)
        self.assertEqual(taking.lot_id, lot_a)
        self.assertEqual(taking.wms_issue_report_id, report)

    def _assert_multiswap_partial_keeps_only_root_allocation(self, second_qty):
        product = self._make_product("Article issue chaîne", "PIR-CHAIN")
        original = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="CHAIN-A",
        ).package_id
        other = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="CHAIN-OTHER",
        ).package_id
        first = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="CHAIN-B",
        ).package_id
        second = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 4), name="CHAIN-C",
        ).package_id
        for package in original | other | first | second:
            package.quant_ids.owner_id = self.alpha
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PIR-CHAIN", "", 40, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original | other)
        self._report_wizard(picking, original).action_confirm()
        report_a = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report_a.with_user(self.coordinator).action_wms_approve_replacement(
            first, "Premier remplacement"
        )
        self.assertEqual(sum(self._scan(
            picking, first, self.picker, reason="Palette A inaccessible"
        ).mapped("qty_picked")), 10)
        first.quant_ids.location_id.barcode = "ISSUE-CHAIN-B-POS"
        wizard = self._report_wizard(picking, first)
        wizard.physical_move_declaration = "needs_return"
        wizard.action_confirm()
        report_b = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        self.assertEqual(report_b.root_package_id, original)
        report_b.with_user(self.picker).action_wms_record_return_scan(
            first.name, "ISSUE-CHAIN-B-POS"
        )
        report_b.with_user(self.coordinator).action_wms_approve_replacement(
            second, "Second remplacement"
        )
        screen = self._scan_screen(picking, second, self.picker)
        screen.wms_swap_reason = "Palette B inaccessible"
        screen.product_qty = second_qty
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == second
        ).mapped("qty_picked")), second_qty)
        self._scan(picking, other, self.picker)
        for report in report_a | report_b:
            report.with_user(self.coordinator).action_wms_authorize_partial(
                "Accord client pour expédition partielle"
            )
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.product_uom_qty, 30 - second_qty)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 30 - second_qty)
        self.assertFalse(backorder.move_line_ids.filtered(
            lambda line: line.package_id == first
        ))

    def test_multiswap_partial_keeps_only_root_allocation(self):
        self._assert_multiswap_partial_keeps_only_root_allocation(5)

    def test_multiswap_full_second_report_keeps_root_allocation(self):
        self._assert_multiswap_partial_keeps_only_root_allocation(10)

    def test_authorized_shortage_uses_native_backorder_with_exact_pallet(self):
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PA-082", "", 60, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 2)
        reported = picking.move_line_ids.sorted(
            key=lambda line: -line.quantity
        )[0].package_id
        other = reserved - reported
        self._report_wizard(picking, reported).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_refuse(
            "Palette inutilisable", original_usable=False
        )
        self._scan(picking, other, self.picker)
        with self.assertRaisesRegex(UserError, "customer's authorization"):
            picking._wms_check_issue_partial_authorization()
        report.with_user(self.coordinator).action_wms_authorize_partial(
            "Consigne client pour expédier les dix cartons préparés"
        )
        result = picking.button_validate()
        self.assertNotEqual(
            isinstance(result, dict) and result.get("res_model"),
            "stock.backorder.confirmation",
        )
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.wms_outbound_request_id, request)
        retained = backorder.move_line_ids.filtered(
            lambda line: line.package_id == reported
        )
        self.assertEqual(len(retained), 1)
        self.assertEqual(retained.quantity_product_uom, report.planned_qty)
        self.assertEqual(retained.location_id, report.original_location_id)
        action = report.with_user(
            self.coordinator
        ).action_wms_open_partial_authorization()
        self.assertEqual(
            action["context"]["default_picking_id"], backorder.id
        )
        self.env["wms.pallet.issue.partial.wizard"].with_user(
            self.coordinator
        ).create({
            "report_id": report.id,
            "picking_id": backorder.id,
            "reference": "Consigne client pour le reliquat",
        }).action_confirm()
        self.assertTrue(report.authorization_ids.filtered(
            lambda auth: auth.picking_id == backorder
        ))
        backorder.user_id = self.picker
        self._report_wizard(backorder, reported).action_confirm()
        self.assertEqual(len(self.env["wms.pallet.issue.report"].search([
            ("planned_package_id", "=", reported.id),
        ])), 2)

    def test_report_preserves_an_earlier_scan(self):
        picking, reserved, _other = self._exit(qty=40)
        scanned = self._scan(picking, reserved[1], self.picker)
        self.assertTrue(scanned)
        before = self._stock_state(picking)
        self._report_wizard(picking, reserved[0]).action_confirm()
        self.assertEqual(self._stock_state(picking), before)

    def test_report_after_control_reopens_only_reported_pallet(self):
        self.picking_type_out.wms_exit_control_required = True
        picking, reserved, _free = self._exit(qty=40)
        first, second = reserved[0], reserved[1]
        self._scan(picking, first, self.picker)
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.picker
        ).browse(picking.with_user(self.picker).action_barcode_scan()["res_id"])
        screen._barcode_scanned = second.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        original = picking.move_line_ids.filtered(
            lambda line: line.package_id == first
        )
        other = picking.move_line_ids.filtered(
            lambda line: line.package_id == second
        )
        if not sum(other.mapped("qty_picked")):
            self.assertEqual(screen.package_id, second, screen.message)
            screen.product_qty = 10
            self.assertTrue(screen.action_confirm(), screen.message)
        self.assertGreater(sum(original.mapped("qty_picked")), 0)
        self.assertTrue(original.filtered("barcode_scanned"))
        self.assertGreater(sum(other.mapped("qty_picked")), 0)
        self.assertTrue(other.filtered("barcode_scanned"))
        picking.with_user(self.coordinator).action_wms_exit_control()
        reservation = sum(original.mapped("quantity"))
        other_scan = [
            (line.id, line.qty_picked, line.barcode_scanned)
            for line in other.sorted("id")
        ]
        self._report_wizard(picking, first).action_confirm()
        self.assertEqual(sum(original.mapped("quantity")), reservation)
        self.assertFalse(original.filtered("qty_picked"))
        self.assertFalse(original.filtered("barcode_scanned"))
        self.assertEqual(
            [
                (line.id, line.qty_picked, line.barcode_scanned)
                for line in other.sorted("id")
            ], other_scan
        )
        self.assertNotEqual(picking.wms_exit_control_state, "controlled")

    def test_direct_delivery_photo_partial_uses_native_backorder(self):
        picking, reserved, _free = self._exit(qty=20)
        self._report_wizard(picking, reserved).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_allow_original(
            "Palette vérifiée utilisable"
        )
        self.assertEqual(sum(self._scan(
            picking, reserved, self.picker
        ).mapped("qty_picked")), 10)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 10)

    def test_direct_child_keeps_unreported_planned_pallet_scannable(self):
        product = self._make_product("Article direct reliquat", "PIR-DIRECT-C")
        original = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="DIRECT-A",
        ).package_id
        other = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="DIRECT-C",
        ).package_id
        for package in original | other:
            package.quant_ids.owner_id = self.alpha
        # L'original reste strictement plus ancien après l'ajout de stock.
        # Sans dates distinctes, Odoo arrondit les deux entrées à la seconde
        # et le choix du reliquat dépend de l'instant de création du test.
        original.quant_ids.in_date = "2020-01-01 00:00:00"
        other.quant_ids.in_date = "2020-02-01 00:00:00"
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "wms_picking_strategy": "fifo",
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
        self.assertEqual(picking.move_line_ids.package_id, original | other)
        self.env["stock.quant"]._update_available_quantity(
            product, original.quant_ids.location_id, 10,
            package_id=original, owner_id=self.alpha,
        )
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_allow_original(
            "Palette A inspectée utilisable"
        )
        self.assertEqual(sum(self._scan(
            picking, original, self.picker
        ).mapped("qty_picked")), 10)
        picking.button_validate()
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        child.user_id = self.picker
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("quantity_product_uom")), 10, child.move_line_ids.read([
            "package_id", "quantity", "qty_picked", "state",
        ]))
        other_lines = self._scan(child, other, self.picker)
        self.assertEqual(sum(other_lines.mapped("qty_picked")), 10)
        self.assertFalse(other_lines.wms_issue_report_id)
        original_screen = self._scan_screen(child, original, self.picker)
        original_screen.product_qty = 20
        self.assertTrue(original_screen.action_confirm(), original_screen.message)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("qty_picked")), 20)
        child.button_validate()
        self.assertEqual(child.state, "done")

    def _direct_reported_root_fully_picked(self):
        picking, reserved, _free = self._exit(qty=40)
        original, other = reserved.sorted("name")
        picking.wms_picking_strategy = "fifo"
        original.quant_ids.in_date = "2020-01-01 00:00:00"
        other.quant_ids.in_date = "2020-02-01 00:00:00"
        self.env["stock.quant"]._update_available_quantity(
            self.product, original.quant_ids.location_id, 10,
            package_id=original, owner_id=self.alpha,
        )
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_allow_original(
            "Palette d'origine utilisable"
        )
        screen = self._scan_screen(picking, original, self.picker)
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("qty_picked")), 30)
        return picking, original, other

    def test_direct_child_keeps_other_planned_when_reported_root_fully_picked(self):
        picking, original, other = self._direct_reported_root_fully_picked()
        picking.button_validate()
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 0)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("quantity_product_uom")), 10)

    def test_direct_fully_picked_root_does_not_force_native_backorder(self):
        picking, _original, _other = self._direct_reported_root_fully_picked()
        picking.picking_type_id.create_backorder = "never"
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.backorder_ids)

    def test_direct_skipped_reported_move_ignores_other_moves_backorder(self):
        picking, _original, _other = self._direct_reported_root_fully_picked()
        extra_product = self._make_product(
            "Article avec reliquat distinct", "PIR-MIXED-BO"
        )
        extra_pallet = self._make_pallet(
            extra_product, 10, owner=self.alpha,
            expiry_date=date(2027, 5, 1), name="MIXED-BO",
        ).package_id
        extra_pallet.quant_ids.owner_id = self.alpha
        extra_move = self.env["stock.move"].create({
            "picking_id": picking.id,
            "product_id": extra_product.id,
            "product_uom_qty": 20,
            "uom_id": extra_product.uom_id.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        })
        extra_move._action_confirm()
        extra_move._action_assign()
        self.assertEqual(extra_move.move_line_ids.package_id, extra_pallet)
        with_scan_mark_guard(extra_move.move_line_ids.with_user(self.picker)).write({
            "qty_picked": 10,
            "barcode_scanned": True,
        })
        reported_move = picking.move_ids - extra_move
        reported_move.sudo().barcode_backorder_action = "skip_backorder"
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        self.assertEqual(child.move_ids.product_id, extra_product)
        self.assertEqual(child.move_ids.product_uom_qty, 10)

    def test_direct_child_tops_up_when_other_planned_stock_shrinks(self):
        picking, reserved, _free = self._exit(qty=40)
        original, other = reserved[0], reserved[1]
        picking.wms_picking_strategy = "fifo"
        original.quant_ids.in_date = "2020-01-01 00:00:00"
        other.quant_ids.in_date = "2020-02-01 00:00:00"
        self.env["stock.quant"]._update_available_quantity(
            self.product, original.quant_ids.location_id, 10,
            package_id=original, owner_id=self.alpha,
        )
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_allow_original(
            "Palette d'origine utilisable"
        )
        self.assertEqual(sum(self._scan(
            picking, original, self.picker
        ).mapped("qty_picked")), 10)
        # La réservation planifiée existe encore, mais son quant physique
        # ne couvre plus cette réservation au moment de créer le reliquat.
        self.env["stock.quant"]._update_available_quantity(
            self.product, other.quant_ids.location_id, -29,
            package_id=other, owner_id=self.alpha,
        )
        picking.button_validate()
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 29)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("quantity_product_uom")), 1)

    def test_direct_child_keeps_unowned_planned_package_when_allowed(self):
        product = self._make_product("Article reliquat sans owner", "PIR-UNOWNED")
        original = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="UNOWNED-A",
        ).package_id
        original.quant_ids.owner_id = self.alpha
        other = self.env["stock.package"].create({"name": "PACK-PIR-UNOWNED-C"})
        self.env["stock.quant"].create({
            "product_id": product.id,
            "location_id": self.shelf.id,
            "quantity": 10,
            "package_id": other.id,
        })
        original.quant_ids.in_date = "2020-01-01 00:00:00"
        other.quant_ids.in_date = "2020-02-01 00:00:00"
        self.picking_type_out.owner_restriction = "partner_or_unassigned"
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "wms_picking_strategy": "fifo",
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
        self.assertEqual(picking.move_line_ids.package_id, original | other)
        self.assertFalse(picking.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).owner_id)
        self.env["stock.quant"]._update_available_quantity(
            product, original.quant_ids.location_id, 10,
            package_id=original, owner_id=self.alpha,
        )
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_allow_original(
            "Palette d'origine utilisable"
        )
        self.assertEqual(sum(self._scan(
            picking, original, self.picker
        ).mapped("qty_picked")), 10)
        picking.button_validate()
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 20)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("quantity_product_uom")), 10)

    def test_direct_child_keeps_unpicked_remainder_of_other_planned_pallet(self):
        product = self._make_product("Article reliquat prélevé", "PIR-PART")
        original = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="PART-A",
        ).package_id
        other = self._make_pallet(
            product, 10, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="PART-C",
        ).package_id
        for package in original | other:
            package.quant_ids.owner_id = self.alpha
        original.quant_ids.in_date = "2020-01-01 00:00:00"
        other.quant_ids.in_date = "2020-02-01 00:00:00"
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "wms_picking_strategy": "fifo",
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
        self.assertEqual(picking.move_line_ids.package_id, original | other)
        other_line = picking.move_line_ids.filtered(
            lambda line: line.package_id == other
        )
        with_scan_mark_guard(other_line.with_user(self.picker)).write({
            "qty_picked": 4, "barcode_scanned": True,
            "result_package_id": False,
        })
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("qty_picked")), 4)
        self.env["stock.quant"]._update_available_quantity(
            product, original.quant_ids.location_id, 10,
            package_id=original, owner_id=self.alpha,
        )
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_allow_original(
            "Palette d'origine utilisable"
        )
        self.assertEqual(sum(self._scan(
            picking, original, self.picker
        ).mapped("qty_picked")), 10)
        picking.button_validate()
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity_product_uom")), 20)
        self.assertEqual(sum(child.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("quantity_product_uom")), 6)

    def test_earlier_replacement_does_not_reopen_shipped_original_shortage(self):
        product = self._make_product("Article décisions successives", "PIR-OLD")
        original = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 1), name="OLD-A",
        ).package_id
        other = self._make_pallet(
            product, 40, owner=self.alpha,
            expiry_date=date(2027, 1, 2), name="OLD-C",
        ).package_id
        replacement = self._make_pallet(
            product, 30, owner=self.alpha,
            expiry_date=date(2027, 1, 3), name="OLD-B",
        ).package_id
        for package in original | other | replacement:
            package.quant_ids.owner_id = self.alpha
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PIR-OLD", "", 60, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original | other)
        self._report_wizard(picking, original).action_confirm()
        reports = self.env["wms.pallet.issue.report"]
        old = reports.search([("picking_id", "=", picking.id)])
        old.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "Première décision vers B"
        )
        self._report_wizard(picking, original).action_confirm()
        current = reports.search([
            ("picking_id", "=", picking.id),
        ], order="id desc", limit=1)
        current.with_user(self.coordinator).action_wms_allow_original(
            "Nouvelle inspection, A utilisable"
        )
        original_screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.picker
        ).browse(picking.with_user(self.picker).action_barcode_scan()["res_id"])
        original_screen._barcode_scanned = original.name
        original_screen._on_barcode_scanned()
        original_screen.dummy_on_barcode_scanned()
        if not picking.move_line_ids.filtered(
            lambda line: line.package_id == original and line.qty_picked
        ):
            original_screen.product_qty = 30
            self.assertTrue(original_screen.action_confirm(), original_screen.message)
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("qty_picked")), 30)
        self.assertEqual(sum(self._scan(
            picking, other, self.picker
        ).mapped("qty_picked")), 10)
        picking.button_validate()
        child = picking.backorder_ids
        self.assertEqual(len(child), 1)
        self.assertEqual(child.move_ids.product_uom_qty, 20)
        child.user_id = self.picker
        self.assertEqual(sum(self._scan(
            child, other, self.picker
        ).mapped("qty_picked")), 10)
        self.assertFalse(old._wms_issue_short_on(child))
        child.button_validate()
        self.assertEqual(child.state, "done")

    def test_usable_original_shipped_on_parent_needs_no_new_consent(self):
        product = self._make_product("Article original utilisable", "PIR-USE")
        original = self._make_pallet(
            product, 30, owner=self.alpha, name="USE-A"
        ).package_id
        other = self._make_pallet(
            product, 10, owner=self.alpha, name="USE-C"
        ).package_id
        for package in original | other:
            package.quant_ids.owner_id = self.alpha
        request = self._make_request()
        request.user_id = self.coordinator
        self._import(request, [
            list(HEADER),
            ["REF-ISSUE", "PIR-USE", "", 40, "carton", "", "", ""],
        ])
        picking = request.action_generate_picking()
        picking.user_id = self.picker
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original | other)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        self.env["stock.quant"]._update_available_quantity(
            product, original.quant_ids.location_id, 20,
            package_id=original, owner_id=self.alpha,
        )
        original.wms_pallet_id.carton_qty = 50
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        self._report_wizard(picking, original).action_confirm()
        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.with_user(self.coordinator).action_wms_allow_original(
            "Originale utilisable après contrôle"
        )
        self.assertEqual(sum(self._scan(
            picking, original, self.picker
        ).mapped("qty_picked")), 10)
        competing = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 20,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        competing.action_confirm()
        competing.action_assign()
        self.assertEqual(competing.move_line_ids.package_id, original)
        self.assertEqual(sum(competing.move_line_ids.mapped("quantity")), 20)
        report.with_user(self.coordinator).action_wms_authorize_partial(
            "Accord client pour dix cartons"
        )
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(backorder.move_ids.product_uom_qty, 30)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("quantity")), 20)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == other
        ).mapped("quantity")), 10)
        backorder.user_id = self.picker
        for _attempt in range(3):
            counted = sum(backorder.move_line_ids.filtered(
                lambda line: line.package_id == original
            ).mapped("qty_picked"))
            if counted >= 20:
                break
            screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
                self.picker
            ).browse(backorder.with_user(
                self.picker
            ).action_barcode_scan()["res_id"])
            screen._barcode_scanned = original.name
            screen._on_barcode_scanned()
            screen.dummy_on_barcode_scanned()
            after_scan = sum(backorder.move_line_ids.filtered(
                lambda line: line.package_id == original
            ).mapped("qty_picked"))
            if after_scan == counted:
                self.assertEqual(
                    screen.package_id, original,
                    (screen.message, counted, backorder.move_line_ids.read([
                        "quantity", "qty_picked", "package_id",
                    ])),
                )
                screen.product_qty = 20 - counted
                self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(backorder.move_line_ids.filtered(
            lambda line: line.package_id == original
        ).mapped("qty_picked")), 20)
        self.assertFalse(report._wms_issue_short_on(backorder))
        self.assertFalse(report.authorization_ids.filtered(
            lambda auth: auth.picking_id == backorder
        ))
        backorder.button_validate()
        self.assertEqual(backorder.state, "done")
        self.assertEqual(backorder.backorder_ids.move_ids.product_uom_qty, 10)

    def test_policy_disabled_keeps_normal_scan_entry(self):
        picking, reserved, _other = self._exit()
        self.picking_type_out.wms_swap_approval_required = False
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.picker
        ).browse(
            picking.with_user(self.picker).action_barcode_scan()["res_id"]
        )
        self.assertFalse(scan.wms_issue_report_enabled)
        with self.assertRaises(AccessError):
            scan.action_wms_open_pallet_issue_report()
        self.assertTrue(self._scan(picking, reserved, self.picker))

    def _root_guard_shared_delivery(self):
        product = self._make_product("Shared root guard", "PIR-ROOT-GUARD")
        packages = self.env["stock.package"]
        for name, day, qty in (("A", 1, 10), ("D", 2, 10),
                               ("B", 3, 30), ("C", 4, 30)):
            packages |= self._make_pallet(
                product, qty, owner=self.alpha,
                expiry_date=date(2027, 1, day), name="ROOT-%s" % name,
            ).package_id
        for package in packages:
            package.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "user_id": self.picker.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": 20,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, packages[:2])
        return picking, packages

    def _root_guard_historical_report(self, picking, package, root, others=None):
        lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == root
            or line.wms_issue_report_id.root_package_id == root
        )
        self.assertEqual(len(lines.move_id), 1)
        wizard = self.env["wms.pallet.issue.wizard"].with_user(
            self.picker
        ).create({
            "picking_id": picking.id,
            "planned_package_id": package.id,
            "photo": PHOTO,
            "physical_move_declaration": "never_moved",
        })
        other_packages = others or self.env["stock.package"]
        return create_pallet_issue_report(self.env, {
            "picking_id": picking.id,
            "move_id": lines.move_id.id,
            "planned_package_id": package.id,
            "root_package_id": root.id,
            "original_location_id": package.quant_ids.location_id.id,
            "owner_id": self.alpha.id,
            "company_id": picking.company_id.id,
            "user_id": self.picker.id,
            "reported_at": fields.Datetime.now(),
            "photo": PHOTO,
            "physical_move_declaration": "never_moved",
            "original_stock_snapshot": self.env[
                "wms.pallet.issue.report"
            ]._wms_stock_snapshot(package),
            "planned_qty": 10,
            "other_planned_package_ids": [Command.set(other_packages.ids)],
            "source_wizard_id": wizard.id,
        })

    def test_governed_scan_keeps_other_root_line_untouched(self):
        picking, packages = self._root_guard_shared_delivery()
        first, second, replacement, _successor = packages
        reports = self.env["wms.pallet.issue.report"]
        for root in first | second:
            self._report_wizard(picking, root).action_confirm()
            reports.search([
                ("picking_id", "=", picking.id),
                ("planned_package_id", "=", root.id),
            ]).with_user(self.coordinator).action_wms_approve_replacement(
                replacement, "Shared B"
            )
        self._scan(picking, replacement, self.picker)
        self._scan(picking, replacement, self.picker)
        lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == replacement
        ).sorted("id")
        self.assertEqual(lines.wms_issue_report_id.root_package_id,
                         first | second)
        lines.write({
            "qty_picked": 0,
            "barcode_scanned": False,
            "barcode_scan_state": "pending",
        })
        second_report = reports.search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", second.id),
        ])
        decision = second_report.decision_ids.sorted("id")[-1:]
        with patch.object(type(reports), "_wms_approved_for_scan",
                          return_value=(second_report, decision, True)):
            self._scan(picking, replacement, self.picker)
        self.assertFalse(lines[0].qty_picked)
        self.assertEqual(lines[0].wms_issue_report_id.root_package_id, first)
        self.assertEqual(lines[1].qty_picked, 10)
        self.assertEqual(lines[1].wms_issue_report_id.root_package_id, second)

    def _assert_historical_other_package_cannot_count_wrong_root(self, reverse):
        picking, packages = self._root_guard_shared_delivery()
        first, second, replacement, successor = packages
        reports = self.env["wms.pallet.issue.report"]
        self._report_wizard(picking, first).action_confirm()
        report_a = reports.search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", first.id),
        ])
        report_a.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "B for A"
        )
        self._scan(picking, replacement, self.picker)
        source = picking.move_line_ids.filtered(
            lambda line: line.package_id == second
        )
        legacy_others = picking.move_line_ids.filtered(
            lambda line: line.move_id == source.move_id
            and line.package_id != second and line.quantity > 0
            and line.wms_issue_report_id.root_package_id != second
        ).package_id
        self.assertIn(replacement, legacy_others)
        report_d = self._root_guard_historical_report(
            picking, second, second, legacy_others
        )
        self.assertIn(replacement, report_d.other_planned_package_ids)
        report_d.with_user(self.coordinator).action_wms_approve_replacement(
            replacement, "B for D"
        )
        self._scan(picking, replacement, self.picker)
        lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == replacement
        ).sorted("id")
        self.assertEqual(len(lines), 2)
        lines.write({
            "qty_picked": 0,
            "barcode_scanned": False,
            "barcode_scan_state": "pending",
        })
        if reverse:
            report_b_a = self._root_guard_historical_report(
                picking, replacement, first
            )
            report_b_a.with_user(self.coordinator).action_wms_allow_original(
                "B usable for A"
            )
            report_b_d = self._root_guard_historical_report(
                picking, replacement, second
            )
            self.assertTrue(reports._wms_blocks_package(picking, replacement))
            report_b_d.with_user(self.coordinator).action_wms_approve_replacement(
                successor, "C for D"
            )
        else:
            report_b_d = self._root_guard_historical_report(
                picking, replacement, second
            )
            report_b_d.with_user(self.coordinator).action_wms_approve_replacement(
                successor, "C for D"
            )
            report_b_a = self._root_guard_historical_report(
                picking, replacement, first
            )
            self.assertTrue(reports._wms_blocks_package(picking, replacement))
            report_b_a.with_user(self.coordinator).action_wms_allow_original(
                "B usable for A"
            )
        stale_d = lines.filtered(
            lambda line: line.wms_issue_report_id.root_package_id == second
        )
        self.assertEqual(len(stale_d), 1)
        with self.assertRaises(UserError):
            stale_d.with_user(self.picker).write({"qty_picked": 10})
        with self.assertRaises(UserError):
            with_scan_mark_guard(stale_d.with_user(self.coordinator)).write({
                "qty_picked": 10, "barcode_scan_state": "done_forced",
            })
        self.assertFalse(stale_d.qty_picked)
        scanned = self._scan(picking, replacement, self.picker).filtered(
            "qty_picked"
        )
        self.assertEqual(len(scanned), 1)
        self.assertEqual(scanned.wms_issue_report_id.root_package_id, first)
        scanned_c = self._scan(picking, successor, self.picker).filtered(
            "qty_picked"
        )
        self.assertEqual(len(scanned_c), 1)
        self.assertEqual(scanned_c.wms_issue_report_id.root_package_id, second)

    def test_historical_other_package_cannot_count_wrong_root(self):
        self._assert_historical_other_package_cannot_count_wrong_root(False)

    def test_historical_other_package_inverse_order_keeps_b_scannable(self):
        self._assert_historical_other_package_cannot_count_wrong_root(True)
