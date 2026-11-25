# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""A whole pallet substitution is proposed before its cartons are counted."""

import base64
from datetime import date, timedelta
from io import BytesIO

from lxml import etree
from PIL import Image

from odoo import fields

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import Form, tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase
from odoo.addons.wms_picking_strategy.models.stock_quant import RESERVE_PACKAGE_KEY


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestAlternativePalletApproval(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.operator = cls.env["res.users"].create({
            "name": "Alternative operator", "login": "alternative.operator",
            "group_ids": [Command.set([
                cls.env.ref("wms_security.group_cariste").id,
                cls.env.ref("stock.group_tracking_lot").id,
                cls.env.ref("stock.group_production_lot").id,
            ])],
        })
        cls.coordinator = cls.env["res.users"].create({
            "name": "Alternative coordinator", "login": "alternative.coordinator",
            "group_ids": [Command.set([
                cls.env.ref("wms_security.group_coordinateur_logistique").id,
                cls.env.ref("stock.group_tracking_lot").id,
                cls.env.ref("stock.group_production_lot").id,
            ])],
        })
        cls.product = cls._make_product("Alternative cartons", "ALT-565")
        cls.pallets = [
            cls._make_pallet(
                cls.product, 30, owner=cls.alpha, expiry_date=date(2027, 5, 1),
                name=name,
            )
            for name in ("ALT-A", "ALT-B")
        ]
        for pallet in cls.pallets:
            pallet.package_id.quant_ids.owner_id = cls.alpha

    def _picking(self, move_uom=None, pallets=None):
        move_uom = move_uom or self.product.uom_id
        pallets = pallets or self.pallets
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": self.product.uom_id._compute_quantity(
                    30, move_uom, round=False
                ),
                "uom_id": move_uom.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(len(picking.move_line_ids.package_id), 1)
        original = picking.move_line_ids.package_id
        proposed = next(
            pallet.package_id for pallet in pallets if pallet.package_id != original
        )
        return picking, original, proposed

    def _screen(self, picking, proposed, user=None):
        user = user or self.operator
        action = picking.with_user(user).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            user
        ).browse(action["res_id"])
        screen._barcode_scanned = proposed.wms_pallet_id.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, proposed, screen.message)
        screen.wms_swap_reason = "Palette initiale inaccessible"
        image = BytesIO()
        Image.new("RGB", (2, 2), "red").save(image, format="PNG")
        screen.wms_alternative_photo = base64.b64encode(image.getvalue()).decode()
        return screen

    def _proposal(self, screen, declare=True):
        action = screen.action_wms_propose_alternative()
        proposal = self.env["wms.alternative.pallet.proposal"].browse(action["res_id"])
        if declare:
            self._return_wizard(proposal).action_declare_never_moved()
        return proposal

    def _return_wizard(self, proposal, picking=None):
        action = proposal.with_user(self.operator).with_context(
            wms_alternative_return_picking_id=picking.id if picking else False
        ).action_open_return_proof()
        return self.env["wms.alternative.return.proof.wizard"].with_user(
            self.operator
        ).browse(action["res_id"])

    def _released_original_then_other_delivery(self):
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "never"
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "RELEASED-RETURN-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        card = screen.todo_line_ids.filtered(lambda item: line in item.line_ids)
        self.assertEqual(len(card), 1)
        card.action_todo_next()
        self.assertEqual(line.quantity, 1)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 1)

        other_type = self.picking_type_out.copy({
            "name": "Other released pallet shipment",
            "sequence_code": "ALT-OTHER-RELEASE",
            "wms_alternative_approval": False,
            "wms_scan_required": False,
            "create_backorder": "never",
        })
        other = self.env["stock.picking"].create({
            "picking_type_id": other_type.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 29,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "wms_restrict_pallet_id": original.wms_pallet_id.id,
            })],
        })
        other.action_confirm()
        other.action_assign()
        self.assertEqual(other.move_line_ids.package_id, original)
        self.assertEqual(sum(other.move_line_ids.mapped("quantity_product_uom")), 29)
        other.move_line_ids.picked = True
        other.button_validate()
        self.assertEqual(other.state, "done")
        self.assertEqual(sum(original.quant_ids.filtered(
            lambda quant: quant.location_id == proposal.original_location_id
        ).mapped("quantity")), 1)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 1)
        return picking, original, proposal

    def _render_final_delivery_note(self, picking):
        content, mimetype = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        self.assertEqual(mimetype, "html")
        self.assertTrue(content)
        return content

    def test_ordinary_delivery_note_has_no_return_section(self):
        picking, _original, _candidate = self._picking()
        content = self._render_final_delivery_note(picking)
        self.assertNotIn(b"Original pallet return", content)

    def test_return_declaration_is_explicit_before_approval(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen, declare=False)
        self.assertFalse(proposal.physical_move_declaration)
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()
        wizard = self._return_wizard(proposal)
        wizard.action_declare_never_moved()
        self.assertEqual(proposal.physical_move_declaration, "never_moved")
        self.assertEqual(proposal.return_declared_by_id, self.operator)
        self.assertTrue(proposal.return_declared_datetime)
        with self.assertRaises(UserError):
            wizard.action_declare_never_moved()
        proposal.with_user(self.coordinator).action_approve()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        content = self._render_final_delivery_note(picking)
        self.assertIn(b"Original pallet return", content)
        self.assertIn(b"Never moved", content)

    def test_moved_original_needs_exact_return_scan_before_approval(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen, declare=False)
        location = proposal.original_location_id
        location.barcode = "RETURN-SLOT-565"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        self.assertEqual(proposal.physical_move_declaration, "needs_return")
        self.assertEqual(picking.move_line_ids.package_id, original)
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()
        wizard.write({
            "pallet_barcode": candidate.wms_pallet_id.barcode,
            "location_barcode": location.barcode,
        })
        with self.assertRaises(UserError):
            wizard.action_confirm_return()
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": "WRONG-SLOT",
        })
        with self.assertRaises(UserError):
            wizard.action_confirm_return()
        self.assertFalse(proposal.return_proved_by_id)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": location.barcode,
        })
        stock_before = original.quant_ids.read([
            "quantity", "reserved_quantity", "location_id",
        ])
        wizard.action_confirm_return()
        self.assertEqual(original.quant_ids.read([
            "quantity", "reserved_quantity", "location_id",
        ]), stock_before)
        self.assertEqual(proposal.return_proved_by_id, self.operator)
        self.assertNotEqual(original.wms_pallet_id.barcode, original.name)
        self.assertEqual(proposal.return_proof_package_barcode, original.name)
        self.assertEqual(proposal.return_proof_location_barcode, location.barcode)
        self.assertTrue(proposal.return_proved_datetime)
        with self.assertRaises(UserError):
            wizard.action_confirm_return()
        proposal.with_user(self.coordinator).action_approve()
        location.barcode = "RELABELLED-AFTER-APPROVAL"
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        content = self._render_final_delivery_note(picking)
        self.assertIn(b"Original pallet return", content)
        self.assertIn(original.name.encode(), content)
        self.assertIn(b"RETURN-SLOT-565", content)

    def test_multiline_label_qr_proves_the_exact_original_package(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "RETURN-QR-SLOT-567"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        qr = original._wms_label_qr_payload()
        self.assertIn("\n", qr)
        wizard.write({
            "pallet_barcode": qr,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        self.assertEqual(proposal.return_proof_package_barcode, qr)
        proposal.with_user(self.coordinator).action_approve()

    def test_cancellation_keeps_unproved_original_reserved_after_refusal(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "RETURN-CANCEL-SLOT-567"
        before = sum(original.quant_ids.mapped("reserved_quantity"))
        with self.assertRaises(UserError):
            picking.action_cancel()
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), before)
        proposal.with_user(self.coordinator).action_refuse()
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        with self.assertRaises(UserError):
            picking.action_cancel()
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))

    def test_unrelated_receipt_cancellation_needs_no_proposal_access(self):
        self.env.company.wms_3pl = False
        buyer = self.env["res.users"].create({
            "name": "Purchase cancellation buyer", "login": "purchase.cancel.buyer",
            "group_ids": [Command.set([
                self.env.ref("base.group_user").id,
                self.env.ref("account.group_account_invoice").id,
            ])],
        })
        self.assertFalse(buyer.has_group("stock.group_stock_user"))
        with self.assertRaises(AccessError):
            self.env["wms.alternative.pallet.proposal"].with_user(buyer).search([])
        receipt = self.env["stock.picking"].create({
            "picking_type_id": self.env.ref("stock.picking_type_in").id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": self.stock.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "uom_id": self.product.uom_id.id,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": self.stock.id,
            })],
        })
        receipt.action_confirm()
        self.assertFalse(receipt.move_ids._wms_alternative_plan_applies())
        self.assertFalse(self.env["wms.alternative.pallet.proposal"].search([
            ("move_id", "in", receipt.move_ids.ids),
        ]))
        receipt.move_ids.with_user(buyer)._action_cancel()
        self.assertEqual(receipt.move_ids.state, "cancel")

    def test_partial_original_count_still_requires_return_proof(self):
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "never"
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "PARTIAL-ORIGINAL-RETURN"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()

        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        original_lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == original
        )
        self.assertEqual(sum(original_lines.mapped("qty_picked")), 1)
        reserved_before = sum(original.quant_ids.mapped("reserved_quantity"))
        self.assertEqual(reserved_before, 30)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.with_context(skip_backorder=True).button_validate()
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.move_ids._action_done(cancel_backorder=True)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")),
                         reserved_before)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        self.assertTrue(proposal.return_proved_datetime)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(sum(original.quant_ids.filtered(
            lambda quant: quant.location_id == proposal.original_location_id
        ).mapped("quantity")), 29)
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))
        self.assertIn(b"PARTIAL-ORIGINAL-RETURN",
                      self._render_final_delivery_note(picking))

    def test_never_moved_declaration_needs_later_return_after_partial_count(self):
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "never"
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        declared_by = proposal.return_declared_by_id
        declared_on = proposal.return_declared_datetime
        proposal.original_location_id.barcode = "LATER-PARTIAL-RETURN"

        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(picking.move_line_ids.mapped("qty_picked")), 1)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)

        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.with_context(skip_backorder=True).button_validate()
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.move_ids._action_done(cancel_backorder=True)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.action_cancel()
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)

        wizard = self._return_wizard(proposal)
        self.assertTrue(wizard.return_scan_expected)
        view = self.env.ref(
            "wms_scan_enforce.view_wms_alternative_return_proof_wizard_form"
        )
        arch = etree.fromstring(wizard.get_view(view.id, "form")["arch"])
        scan_group = arch.xpath("//group[field[@name='pallet_barcode']]")[0]
        scan_button = arch.xpath("//button[@name='action_confirm_return']")[0]
        self.assertEqual(scan_group.get("invisible"), "not return_scan_expected")
        self.assertEqual(scan_button.get("invisible"), "not return_scan_expected")
        self.assertEqual(len(arch.xpath("//field[@name='return_scan_expected']")), 1)
        form = Form(wizard, view=view)
        self.assertTrue(form.return_scan_expected)
        form.pallet_barcode = original.name
        form.location_barcode = proposal.original_location_id.barcode
        form.save()
        wizard.action_confirm_return()
        self.assertFalse(wizard.return_scan_expected)
        self.assertEqual(proposal.physical_move_declaration, "never_moved")
        self.assertEqual(proposal.return_declared_by_id, declared_by)
        self.assertEqual(proposal.return_declared_datetime, declared_on)
        self.assertEqual(proposal.return_proved_by_id, self.operator)
        self.assertTrue(proposal.return_proved_datetime)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))
        content = self._render_final_delivery_note(picking)
        self.assertIn(b"LATER-PARTIAL-RETURN", content)
        self.assertIn(b"Returned", content)
        self.assertNotIn(b"Never moved", content)

    def test_full_original_count_needs_return_before_cancellation(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        proposal.original_location_id.barcode = "FULL-COUNT-RETURN"
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(picking.move_line_ids.mapped("qty_picked")), 30)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.action_cancel()
        wizard = self._return_wizard(proposal)
        self.assertTrue(wizard.return_scan_expected)
        form = Form(
            wizard,
            view="wms_scan_enforce.view_wms_alternative_return_proof_wizard_form",
        )
        form.pallet_barcode = original.name
        form.location_barcode = proposal.original_location_id.barcode
        form.save()
        wizard.action_confirm_return()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))

    def test_finish_card_keeps_original_reservation_until_return_proof(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "CARD-RETURN-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        self.assertEqual(line.qty_picked, 1)
        self.assertEqual(line.quantity, 30)
        card = screen.todo_line_ids.filtered(lambda item: line in item.line_ids)
        self.assertEqual(len(card), 1)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            card.action_todo_next()
        self.assertEqual(line.quantity, 30)
        self.assertEqual(line.qty_picked, 1)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        card.action_todo_next()
        self.assertEqual(line.quantity, 1)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 1)

    def test_reset_card_keeps_never_moved_invalidation(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        proposal.original_location_id.barcode = "RESET-RETURN-SLOT"
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        self.assertEqual(line.qty_picked, 1)
        card = screen.todo_line_ids.filtered(lambda item: line in item.line_ids)
        self.assertEqual(len(card), 1)
        card.action_reset_lines()
        self.assertFalse(line.qty_picked)
        self.assertFalse(line.picked)
        self.assertTrue(proposal.original_count_started)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.action_cancel()
        wizard = self._return_wizard(proposal)
        self.assertTrue(wizard.return_scan_expected)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))

    def test_count_before_declaration_survives_reset_and_scan_mark_clear(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        card = screen.todo_line_ids.filtered(lambda item: line in item.line_ids)
        card.action_reset_lines()
        line.with_user(self.operator).write({"barcode_scanned": False})
        self.assertFalse(line.qty_picked)
        self.assertFalse(line.picked)
        self.assertFalse(line.barcode_scanned)
        self.assertTrue(proposal.original_count_started)
        wizard = self._return_wizard(proposal)
        with self.assertRaisesRegex(UserError, "counting has begun"):
            wizard.action_declare_never_moved()
        wizard.action_declare_needs_return()
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.action_cancel()
        proposal.original_location_id.barcode = "PREDECL-RETURN-SLOT"
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")

    def test_sibling_proposal_inherits_count_evidence_after_reset(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        first = self._proposal(self._screen(picking, candidate), declare=False)
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        screen.todo_line_ids.filtered(
            lambda item: line in item.line_ids
        ).action_reset_lines()
        line.with_user(self.operator).write({"barcode_scanned": False})
        self.assertTrue(first.original_count_started)
        self.assertFalse(first.physical_move_declaration)
        second = self._proposal(self._screen(picking, candidate), declare=False)
        wizard = self._return_wizard(second)
        with self.assertRaisesRegex(UserError, "counting has begun"):
            wizard.action_declare_never_moved()
        wizard.action_declare_needs_return()
        second.original_location_id.barcode = "SIBLING-RETURN-SLOT"
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": second.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        second.with_user(self.coordinator).action_approve()
        self.assertEqual(second.state, "approved")
        self.assertFalse(first.physical_move_declaration)

    def test_later_original_count_invalidates_old_return_until_rescanned(self):
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "never"
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "SECOND-RETURN-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        staged = self._return_wizard(proposal)
        staged.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        self.assertFalse(wizard.pallet_barcode)
        self.assertFalse(wizard.location_barcode)
        self.assertEqual(staged.pallet_barcode, original.name)
        first_proof_at = proposal.return_proved_datetime
        first_proof_by = proposal.return_proved_by_id
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        line.with_user(self.operator).write({"qty_picked": 0})
        self.assertEqual(proposal.return_proved_datetime, first_proof_at)

        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(line.qty_picked, 1)
        self.assertFalse(proposal.return_proved_datetime)
        history = proposal.return_proof_history
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["package_id"], original.id)
        self.assertEqual(history[0]["location_barcode"], "SECOND-RETURN-SLOT")
        self.assertEqual(history[0]["by_id"], first_proof_by.id)
        self.assertEqual(history[0]["proved_at"], fields.Datetime.to_string(first_proof_at))
        self.assertFalse(staged.pallet_barcode)
        self.assertFalse(staged.location_barcode)
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            wizard.action_confirm_return()
        with self.assertRaisesRegex(UserError, "Scan the original pallet"):
            staged.action_confirm_return()
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            picking.with_context(skip_backorder=True).button_validate()
        wizard = self._return_wizard(proposal)
        self.assertTrue(wizard.return_scan_expected)
        with Form(wizard) as form:
            form.pallet_barcode = original.name
            form.location_barcode = proposal.original_location_id.barcode
        wizard.action_confirm_return()
        self.assertTrue(proposal.return_proved_datetime)
        self.assertEqual(len(proposal.return_proof_history), 1)
        card = screen.todo_line_ids.filtered(lambda item: line in item.line_ids)
        self.assertEqual(len(card), 1)
        card.action_todo_next()
        self.assertTrue(proposal.return_proved_datetime)
        self.assertEqual(line.quantity, 1)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 1)

    def test_split_backorder_count_requires_fresh_original_return(self):
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "always"
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "SPLIT-RETURN-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        first_proof_at = proposal.return_proved_datetime
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(picking.state, "done")
        remainder = backorder.move_ids
        self.assertNotEqual(remainder, proposal.move_id)
        self.assertEqual(remainder.move_line_ids.package_id, original)
        self.assertEqual(sum(remainder.move_line_ids.mapped("quantity_product_uom")), 29)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 29)
        first_note = self._render_final_delivery_note(picking)
        self.assertIn(b"SPLIT-RETURN-SLOT", first_note)
        first_snapshot = picking.wms_alternative_return_proof_snapshot
        self.assertTrue(first_snapshot["rows"])

        action = backorder.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertFalse(proposal.return_proved_datetime)
        self.assertEqual(len(proposal.return_proof_history), 1)
        self.assertEqual(picking.wms_alternative_return_proof_snapshot, first_snapshot)
        self.assertEqual(self._render_final_delivery_note(picking), first_note)
        self.assertEqual(
            proposal.return_proof_history[0]["proved_at"],
            fields.Datetime.to_string(first_proof_at),
        )
        later_operator = self.env["res.users"].create({
            "name": "Later original return operator",
            "login": "later.original.return.operator",
            "group_ids": [Command.set([
                self.env.ref("wms_security.group_cariste").id,
                self.env.ref("stock.group_tracking_lot").id,
                self.env.ref("stock.group_production_lot").id,
            ])],
        })
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            backorder.action_cancel()
        action = proposal.with_user(later_operator).action_open_return_proof()
        wizard = self.env["wms.alternative.return.proof.wizard"].with_user(
            later_operator
        ).browse(action["res_id"])
        self.assertTrue(wizard.return_scan_expected)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        self.assertEqual(proposal.return_proved_by_id, later_operator)
        self.assertEqual(picking.wms_alternative_return_proof_snapshot, first_snapshot)
        self.assertEqual(self._render_final_delivery_note(picking), first_note)
        self.assertIn(b"Alternative operator", first_note)
        self.assertNotIn(b"Later original return operator", first_note)
        backorder.action_cancel()
        self.assertEqual(backorder.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))

    def test_sealed_split_descendant_keeps_proof_guard_after_policy_off(self):
        """A sealed plan survives the type flag being switched off mid-flight."""
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "always"
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "SPLIT-POLICY-OFF-RETURN"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        self.assertTrue(proposal.return_proved_datetime)

        self.picking_type_out.wms_alternative_approval = False
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        remainder = backorder.move_ids
        self.assertEqual(
            remainder.wms_alternative_return_origin_move_id, proposal.move_id
        )
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 29)

        action = backorder.with_user(self.operator).action_barcode_scan()
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        scan.product_id = self.product
        scan.location_id = original.quant_ids.location_id
        scan.barcode = original.name
        self.assertTrue(scan.process_barcode_package_id())
        scan.product_qty = 1
        self.assertTrue(scan.action_confirm(), scan.message)
        self.assertFalse(proposal.return_proved_datetime)
        self.assertEqual(len(proposal.return_proof_history), 1)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 29)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            backorder.action_cancel()
        self.assertNotEqual(backorder.state, "cancel")
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 29)

        fresh = self._return_wizard(proposal, picking=backorder)
        fresh.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        fresh.action_confirm_return()
        backorder.action_cancel()
        self.assertEqual(backorder.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))

        # A transfer that was never armed keeps the ordinary native path: no
        # proposal, no proof obligation, and cancellation releases its stock.
        plain_pallet = self._make_pallet(
            self.product, 30, owner=self.alpha, name="PLAIN-A"
        )
        plain_pallet.package_id.quant_ids.owner_id = self.alpha
        plain = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 30,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "wms_restrict_pallet_id": plain_pallet.id,
            })],
        })
        plain.action_confirm()
        plain.action_assign()
        plain_original = plain_pallet.package_id
        self.assertEqual(sum(plain_original.quant_ids.mapped("reserved_quantity")), 30)
        plain.action_cancel()
        self.assertEqual(plain.state, "cancel")
        self.assertFalse(sum(plain_original.quant_ids.mapped("reserved_quantity")))

    def test_full_original_remainder_with_other_package_needs_no_rescan(self):
        third = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-C",
        )
        third.package_id.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 2)
        original = reserved[0]
        other = reserved - original
        candidate = third.package_id if third.package_id not in reserved else (
            (self.pallets[0].package_id | self.pallets[1].package_id) - reserved
        )
        self.assertEqual(len(candidate), 1)
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, candidate)
        screen.wms_alternative_original_package_id = original
        proposal = self._proposal(screen, declare=False)
        proposal.original_location_id.barcode = "A29-RETURN-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        self.picking_type_out.create_backorder = "always"
        action = picking.with_user(self.operator).action_barcode_scan()
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        scan.product_id = self.product
        scan.location_id = original.quant_ids.location_id
        scan.barcode = original.name
        self.assertTrue(scan.process_barcode_package_id())
        scan.product_qty = 1
        self.assertTrue(scan.action_confirm(), scan.message)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        picking.button_validate()
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(sum(
            backorder.move_line_ids.filtered(
                lambda line: line.package_id == original
            ).mapped("quantity_product_uom")
        ), 29)
        self.assertEqual(sum(
            backorder.move_line_ids.filtered(
                lambda line: line.package_id == other
            ).mapped("quantity_product_uom")
        ), 30)
        action = backorder.with_user(self.operator).action_barcode_scan()
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        for package, quantity in ((original, 29), (other, 30)):
            scan.product_id = self.product
            scan.location_id = package.quant_ids.location_id
            scan.barcode = package.name
            self.assertTrue(scan.process_barcode_package_id())
            scan.product_qty = quantity
            self.assertTrue(scan.action_confirm(), scan.message)
        self.assertFalse(proposal.return_proved_datetime)
        backorder.button_validate()
        self.assertEqual(backorder.state, "done")
        self.assertFalse(backorder.backorder_ids)

    def test_second_generation_proposal_tracks_its_own_original_package(self):
        third = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-SECOND-GENERATION",
        )
        third.package_id.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 2)
        first_original = reserved[0]
        second_original = reserved - first_original
        candidate = third.package_id if third.package_id not in reserved else (
            (self.pallets[0].package_id | self.pallets[1].package_id) - reserved
        )
        self.assertEqual(len(candidate), 1)
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "always"
        screen = self._screen(picking, candidate)
        screen.wms_alternative_original_package_id = first_original
        first_proposal = self._proposal(screen, declare=False)
        first_proposal.original_location_id.barcode = "FIRST-GENERATION-SLOT"
        wizard = self._return_wizard(first_proposal)
        wizard.action_declare_needs_return()
        action = picking.with_user(self.operator).action_barcode_scan()
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        scan.product_id = self.product
        scan.location_id = first_original.quant_ids.location_id
        scan.barcode = first_original.name
        self.assertTrue(scan.process_barcode_package_id())
        scan.product_qty = 1
        self.assertTrue(scan.action_confirm(), scan.message)
        wizard.write({
            "pallet_barcode": first_original.name,
            "location_barcode": first_proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        picking.button_validate()
        first_backorder = picking.backorder_ids
        self.assertEqual(len(first_backorder), 1)
        self.assertEqual(
            first_backorder.move_ids.wms_alternative_return_origin_move_id,
            first_proposal.move_id,
        )
        screen = self._screen(first_backorder, candidate)
        screen.wms_alternative_original_package_id = second_original
        second_proposal = self._proposal(screen, declare=False)
        second_proposal.original_location_id.barcode = "SECOND-GENERATION-SLOT"
        wizard = self._return_wizard(second_proposal)
        wizard.action_declare_needs_return()
        action = first_backorder.with_user(self.operator).action_barcode_scan()
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        scan.product_id = self.product
        scan.location_id = second_original.quant_ids.location_id
        scan.barcode = second_original.name
        self.assertTrue(scan.process_barcode_package_id())
        scan.product_qty = 1
        self.assertTrue(scan.action_confirm(), scan.message)
        wizard.write({
            "pallet_barcode": second_original.name,
            "location_barcode": second_proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        first_backorder.button_validate()
        descendant = first_backorder.backorder_ids
        self.assertEqual(len(descendant), 1)
        self.assertEqual(
            descendant.move_ids.wms_alternative_return_origin_move_id,
            first_proposal.move_id,
        )
        self.assertTrue(descendant.wms_alternative_proposals_available)
        action = descendant.with_user(self.operator).action_wms_alternative_proposals()
        visible = self.env["wms.alternative.pallet.proposal"].with_user(
            self.operator
        ).search(action["domain"])
        self.assertIn(second_proposal, visible)
        batch = self.env["stock.picking.batch"].create({})
        with self.assertRaisesRegex(AccessError, "pending or approved alternative"):
            descendant.write({"batch_id": batch.id})

        action = descendant.with_user(self.operator).action_barcode_scan()
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        scan.product_id = self.product
        scan.location_id = second_original.quant_ids.location_id
        scan.barcode = second_original.name
        self.assertTrue(scan.process_barcode_package_id())
        scan.product_qty = 1
        self.assertTrue(scan.action_confirm(), scan.message)
        self.assertFalse(second_proposal.return_proved_datetime)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            descendant.action_cancel()
        wizard = self._return_wizard(second_proposal)
        wizard.write({
            "pallet_barcode": second_original.name,
            "location_barcode": second_proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        descendant.action_cancel()
        self.assertEqual(descendant.state, "cancel")

    def test_proved_partial_release_survives_other_delivery_then_finish(self):
        picking, original, proposal = self._released_original_then_other_delivery()
        picking._wms_check_alternative_return_proof()
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))
        self.assertIn(b"RELEASED-RETURN-SLOT",
                      self._render_final_delivery_note(picking))
        self.assertTrue(proposal.return_proved_datetime)

    def test_recounted_last_carton_keeps_earlier_release_proof_on_note(self):
        picking, original, proposal = self._released_original_then_other_delivery()
        line = picking.move_line_ids.filtered(
            lambda item: item.package_id == original
        )
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        card = screen.todo_line_ids.filtered(lambda item: line in item.line_ids)
        self.assertEqual(len(card), 1)
        card.action_reset_lines()
        self.assertFalse(line.qty_picked)
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        pending = screen.todo_line_ids.filtered(
            lambda item: line in item.line_ids and item.qty_done_rest > 0
        )
        self.assertEqual(len(pending), 1)
        pending.operation_quantities()
        self.assertEqual(line.qty_picked, 1)
        self.assertEqual(sum(picking.move_line_ids.filtered(
            lambda item: item.package_id == original
        ).mapped("quantity_product_uom")), 1)
        self.assertFalse(proposal.return_proved_datetime)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        content = self._render_final_delivery_note(picking)
        self.assertIn(b"Original pallet return", content)
        self.assertIn(b"RELEASED-RETURN-SLOT", content)

    def _check_split_keeps_original_reservation(self, reservation_method):
        item = self._make_product("Manual split cartons", "ALT-MANUAL-SPLIT")
        original_pallet = self._make_pallet(
            item, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-MANUAL-A",
        )
        original_pallet.package_id.quant_ids.owner_id = self.alpha
        self.picking_type_out.reservation_method = reservation_method
        self.picking_type_out.reservation_days_before = 0
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "scheduled_date": fields.Datetime.now() + timedelta(days=30),
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": item.id,
                "product_uom_qty": 40,
                "uom_id": item.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        original = original_pallet.package_id
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        candidate = self._make_pallet(
            item, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-MANUAL-B",
        )
        candidate.package_id.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(
            self._screen(picking, candidate.package_id), declare=False
        )
        self.assertFalse(picking.move_ids.picked)
        self.assertFalse(picking.move_ids._should_assign_at_confirm())
        line = picking.move_line_ids.filtered(
            lambda item: item.package_id == original
        )
        original_line_ids = line.ids
        original_plan = picking.move_ids.wms_alternative_plan_snapshot
        picking.action_split_transfer()
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        self.assertEqual(picking.move_line_ids.ids, original_line_ids)
        self.assertEqual(picking.move_ids.wms_alternative_plan_snapshot,
                         original_plan)
        self.assertEqual(picking.move_ids._wms_current_alternative_plan(),
                         original_plan)
        self.assertEqual(len(picking.backorder_ids), 1)
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.ids, original_line_ids)
        self.assertEqual(picking.move_ids.wms_alternative_plan_snapshot,
                         original_plan)
        other = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": item.id,
                "product_uom_qty": 30,
                "uom_id": item.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "wms_restrict_pallet_id": original.wms_pallet_id.id,
            })],
        })
        other.action_confirm()
        other.action_assign()
        self.assertFalse(other.move_line_ids)
        self.assertFalse(proposal.original_reservation_released)
        self.assertEqual(proposal.state, "pending")
        with self.assertRaisesRegex(UserError, "Declare whether the original"):
            proposal.with_user(self.coordinator).action_approve()

    def test_manual_split_keeps_original_reservation_and_pending_decision(self):
        self._check_split_keeps_original_reservation("manual")

    def test_by_date_split_keeps_original_reservation_and_pending_decision(self):
        self._check_split_keeps_original_reservation("by_date")

    def test_split_parent_and_descendant_keep_proof_on_current_transfer(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(
            self._screen(picking, candidate), declare=False
        )
        proposal.original_location_id.barcode = "SPLIT-CURRENT-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        line = picking.move_line_ids.filtered(
            lambda item: item.package_id == original
        )
        screen.todo_line_ids.filtered(
            lambda item: line in item.line_ids
        ).action_todo_next()
        self.assertEqual(line.quantity, 1)
        picking.action_split_transfer()
        descendant = picking.backorder_ids
        self.assertEqual(len(descendant), 1)
        self.assertEqual(len(proposal._wms_current_original_moves()), 2)
        self.assertTrue(descendant.move_line_ids.filtered(
            lambda item: item.package_id == original
        ))
        action = descendant.with_user(
            self.operator
        ).action_wms_alternative_proposals()
        self.assertEqual(
            action["context"]["wms_alternative_return_picking_id"],
            descendant.id,
        )
        self.assertIn(proposal, self.env[
            "wms.alternative.pallet.proposal"
        ].with_user(self.operator).search(action["domain"]))
        action = descendant.with_user(self.operator).action_barcode_scan()
        scan = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        scan.product_id = self.product
        scan.location_id = original.quant_ids.location_id
        scan.barcode = original.name
        self.assertTrue(scan.process_barcode_package_id())
        scan.product_qty = 1
        self.assertTrue(scan.action_confirm(), scan.message)
        self.assertFalse(proposal.return_proved_datetime)
        self.picking_type_out.create_backorder = "never"
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            descendant.with_context(skip_backorder=True).button_validate()
        fresh = self._return_wizard(proposal, picking=descendant)
        self.assertEqual(fresh.current_picking_id, descendant)
        fresh.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        fresh.action_confirm_return()
        descendant.action_cancel()
        self.assertEqual(descendant.state, "cancel")

    def test_proved_partial_release_survives_other_delivery_then_cancel(self):
        picking, original, proposal = self._released_original_then_other_delivery()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))
        self.assertTrue(proposal.return_proved_datetime)

    def test_wrong_location_line_cannot_hide_reserved_original_on_cancel(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        proposal.original_location_id.barcode = "WRONG-LINE-SLOT"
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        other = self.env["stock.location"].create({
            "name": "Wrong reserved line location", "usage": "internal",
            "location_id": self.stock.id,
        })
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        self.env.cr.execute(
            "UPDATE stock_move_line SET location_id = %s WHERE id = %s",
            [other.id, line.id],
        )
        self.env.invalidate_all()
        with self.assertRaisesRegex(UserError, "Recorded stock does not match"):
            picking.action_cancel()
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)

    def test_full_original_delivery_keeps_no_return_scan_requirement(self):
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.create_backorder = "never"
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertTrue(proposal._wms_original_has_count())
        self.assertFalse(proposal.return_proved_datetime)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))
        self.assertNotIn(b"Never moved", self._render_final_delivery_note(picking))

    def test_partial_completion_cannot_release_unproved_original(self):
        self.picking_type_out.wms_alternative_approval = True
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(len(picking.move_line_ids.package_id), 2)
        original, leaving = picking.move_line_ids.package_id
        candidate = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-PARTIAL-RETURN",
        )
        candidate.package_id.quant_ids.owner_id = self.alpha
        proposal_screen = self._screen(picking, candidate.package_id)
        proposal_screen.wms_alternative_original_package_id = original
        proposal = self._proposal(proposal_screen, declare=False)
        proposal.original_location_id.barcode = "PARTIAL-RETURN-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()

        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = leaving.quant_ids.location_id
        screen.barcode = leaving.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)

        for proposal_state in ("pending", "refused"):
            with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
                picking.with_context(skip_backorder=True).button_validate()
            with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
                picking.move_ids._action_done(cancel_backorder=True)
            self.assertEqual(
                set(picking.move_line_ids.package_id.ids),
                {original.id, leaving.id},
            )
            self.assertEqual(
                sum(original.quant_ids.mapped("reserved_quantity")), 30,
            )
            if proposal_state == "pending":
                proposal.with_user(self.coordinator).action_refuse()

        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        picking._wms_check_alternative_return_proof()

    def test_distinct_unpicked_original_retains_reservation_on_native_backorder(self):
        for pallet in self.alpha_pallets_a:
            pallet.package_id.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": qty,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }) for product, qty in ((self.product_a, 50), (self.product, 30))],
        })
        picking.action_confirm()
        picking.action_assign()
        original_move = picking.move_ids.filtered(
            lambda move: move.product_id == self.product
        )
        original = original_move.move_line_ids.package_id
        self.assertEqual(len(original), 1)
        proposed = next(
            pallet.package_id for pallet in self.pallets if pallet.package_id != original
        )
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(self._screen(picking, proposed), declare=False)
        original_line_ids = original_move.move_line_ids.ids
        reserved_before = sum(original.quant_ids.mapped("reserved_quantity"))
        self.assertEqual(reserved_before, 30)
        first = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_a
        ).package_id
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product_a
        screen.location_id = first.quant_ids.location_id
        screen.barcode = first.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)

        self.picking_type_out.create_backorder = "never"
        with self.assertRaisesRegex(UserError, "Declare whether the original"):
            picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        self.picking_type_out.create_backorder = "always"
        self.assertTrue(picking.with_context(
            stock_barcodes_validate_picking=True
        ).button_validate())
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(original_move.picking_id, backorder)
        self.assertEqual(original_move.move_line_ids.ids, original_line_ids)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        self.assertFalse(proposal.physical_move_declaration)
        first_note = self._render_final_delivery_note(picking)
        self.assertNotIn(b"Original pallet return", first_note)
        self.assertEqual(picking.wms_alternative_return_proof_snapshot, {"rows": []})
        with self.assertRaisesRegex(UserError, "Declare whether the original"):
            backorder.action_cancel()
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        proposal.original_location_id.barcode = "BACKORDER-RETURN-SLOT"
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        self.assertNotIn(b"Original pallet return",
                         self._render_final_delivery_note(picking))
        self.assertEqual(picking.wms_alternative_return_proof_snapshot, {"rows": []})
        backorder.action_cancel()
        self.assertEqual(backorder.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))

    def test_direct_done_of_picked_sibling_retains_unpicked_original(self):
        for pallet in self.alpha_pallets_a:
            pallet.package_id.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": qty,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }) for product, qty in ((self.product_a, 50), (self.product, 30))],
        })
        picking.action_confirm()
        picking.action_assign()
        original_move = picking.move_ids.filtered(
            lambda move: move.product_id == self.product
        )
        original = original_move.move_line_ids.package_id
        candidate = next(
            pallet.package_id for pallet in self.pallets
            if pallet.package_id != original
        )
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(
            self._screen(picking, candidate), declare=False
        )
        original_line_ids = original_move.move_line_ids.ids
        first = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_a
        ).package_id
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product_a
        screen.location_id = first.quant_ids.location_id
        screen.barcode = first.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        picked = picking.move_ids - original_move
        self.assertTrue(picked.picked)
        picked._action_done(cancel_backorder=False)
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(original_move.picking_id, backorder)
        self.assertEqual(original_move.move_line_ids.ids, original_line_ids)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        self.assertFalse(proposal.physical_move_declaration)

    def test_intact_native_backorder_then_split_keeps_original_lineage(self):
        picking, original, candidate = self._picking()
        original_move = picking.move_ids
        sibling = self.env["stock.move"].create({
            "picking_id": picking.id,
            "product_id": self.product_a.id,
            "product_uom_qty": 50,
            "uom_id": self.product_a.uom_id.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        })
        sibling._action_confirm()
        sibling._action_assign()
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        first = sibling.move_line_ids.package_id
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product_a
        screen.location_id = first.quant_ids.location_id
        screen.barcode = first.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        self.picking_type_out.create_backorder = "always"
        self.assertTrue(picking.with_context(
            stock_barcodes_validate_picking=True
        ).button_validate())
        backorder = picking.backorder_ids
        self.assertEqual(original_move.picking_id, backorder)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)

        action = backorder.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        proposal.original_location_id.barcode = "DOUBLE-BACKORDER-SLOT"
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        backorder.button_validate()
        descendant = backorder.backorder_ids
        self.assertEqual(len(descendant), 1)
        descendant_move = descendant.move_ids
        self.assertNotEqual(descendant_move, original_move)
        self.assertEqual(descendant_move.wms_alternative_return_origin_move_id,
                         original_move)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 29)
        action = descendant.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertFalse(proposal.return_proved_datetime)
        with self.assertRaisesRegex(UserError, "Scan the returned original pallet"):
            descendant.action_cancel()
        wizard = self._return_wizard(proposal)
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        descendant.action_cancel()
        self.assertEqual(descendant.state, "cancel")

    def test_native_return_origin_link_rejects_client_defaults(self):
        picking, _original, _candidate = self._picking()
        with self.assertRaises(AccessError):
            self.env["stock.move"].with_user(self.operator).with_context(
                default_wms_alternative_return_origin_move_id=picking.move_ids.id,
            ).create({
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 1,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })
        with self.assertRaises(AccessError):
            picking.move_ids.with_user(self.operator).write({
                "wms_alternative_return_origin_move_id": picking.move_ids.id,
            })

    def test_closed_operation_rejects_late_return_declaration(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.with_user(self.coordinator).action_refuse()
        wizard = self._return_wizard(proposal)
        self.env.cr.execute(
            "UPDATE stock_picking SET state = %s WHERE id = %s",
            ["done", picking.id],
        )
        self.env.invalidate_all()
        picking._wms_check_alternative_return_proof()
        with self.assertRaises(AccessError):
            wizard.action_declare_needs_return()
        self.assertFalse(proposal.physical_move_declaration)
        self.env.cr.execute(
            "UPDATE stock_picking SET state = %s WHERE id = %s",
            ["assigned", picking.id],
        )
        self.env.cr.execute(
            "UPDATE stock_move SET state = %s WHERE id = %s",
            ["cancel", picking.move_ids.id],
        )
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            wizard.action_declare_needs_return()
        self.assertFalse(proposal.physical_move_declaration)

    def test_historical_pending_proposal_requires_proof_before_release(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        # An open proposal created before this workflow has the default False.
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal SET "
            "return_proof_required = FALSE WHERE id = %s", [proposal.id],
        )
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()
        with self.assertRaises(UserError):
            picking.action_cancel()
        self.assertEqual(picking.move_line_ids.package_id, original)
        self._return_wizard(proposal).action_declare_never_moved()
        proposal.with_user(self.coordinator).action_approve()
        self.assertTrue(proposal.return_proof_required)
        self.assertEqual(proposal.state, "approved")

    def test_refused_never_moved_ignores_candidate_reservation(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.with_user(self.coordinator).action_refuse()
        another_picking, another_reserved, _ = self._picking()
        self.assertEqual(another_reserved, candidate)
        self._return_wizard(proposal).action_declare_never_moved()
        self.assertEqual(proposal.physical_move_declaration, "never_moved")
        self.assertEqual(picking.move_line_ids.package_id, original)
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertEqual(another_picking.move_line_ids.package_id, candidate)

    def test_direct_wizard_create_and_default_cannot_read_foreign_company(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        other_company = self.env["res.company"].create({"name": "Other return 567"})
        self.operator.company_ids = [Command.link(other_company.id)]
        foreign_env = self.env["wms.alternative.return.proof.wizard"].with_user(
            self.operator
        ).with_context(allowed_company_ids=[other_company.id])
        with self.assertRaises(AccessError):
            foreign_env.create({"proposal_id": proposal.id})
        with self.assertRaises(AccessError):
            foreign_env.with_context(default_proposal_id=proposal.id).create({})
        wizard = self._return_wizard(proposal)
        with self.assertRaises(AccessError):
            wizard.with_context(
                allowed_company_ids=[other_company.id]
            ).read(["original_package_id", "original_location_id"])

    def test_historical_completed_delivery_note_needs_no_retroactive_proof(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal SET "
            "return_proof_required = FALSE, physical_move_declaration = NULL, "
            "return_declared_by_id = NULL, return_declared_datetime = NULL "
            "WHERE id = %s",
            [proposal.id],
        )
        self.env.cr.execute(
            "UPDATE stock_picking SET wms_alternative_return_proof_snapshot = NULL "
            "WHERE id = %s", [picking.id],
        )
        self.env.invalidate_all(flush=False)
        self.assertFalse(proposal.physical_move_declaration)
        self.assertFalse(picking.wms_alternative_return_proof_snapshot)
        content = self._render_final_delivery_note(picking)
        self.assertNotIn(b"Original pallet return", content)

    def test_historical_approved_open_transfer_keeps_existing_flow(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal SET "
            "return_proof_required = FALSE, physical_move_declaration = NULL, "
            "return_declared_by_id = NULL, return_declared_datetime = NULL "
            "WHERE id = %s", [proposal.id],
        )
        self.env.invalidate_all()
        self.assertFalse(proposal.return_proof_required)
        picking._wms_check_alternative_return_proof()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertNotIn(b"Original pallet return",
                         self._render_final_delivery_note(picking))

    def test_historical_superseded_decision_keeps_existing_flow(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, second = self._picking()
        first = self._proposal(self._screen(picking, second))
        first.with_user(self.coordinator).action_approve()
        third = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-HISTORICAL-CHAIN",
        )
        third.package_id.quant_ids.owner_id = self.alpha
        later = self._proposal(self._screen(picking, third.package_id))
        later.with_user(self.coordinator).action_approve()
        self.assertEqual(first.state, "superseded")
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal SET "
            "return_proof_required = FALSE, physical_move_declaration = NULL, "
            "return_declared_by_id = NULL, return_declared_datetime = NULL "
            "WHERE id IN %s", [tuple((first | later).ids)],
        )
        self.env.invalidate_all()
        picking._wms_check_alternative_return_proof()
        self.assertNotIn(b"Original pallet return",
                         self._render_final_delivery_note(picking))

    def test_proposal_rejects_reserved_slot_different_from_current_stock(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        other = self.env["stock.location"].create({
            "name": "Different slot 567", "usage": "internal",
            "location_id": self.stock.id,
        })
        line = picking.move_line_ids.filtered(lambda item: item.package_id == original)
        self.env.cr.execute(
            "UPDATE stock_move_line SET location_id = %s WHERE id = %s",
            [other.id, line.id],
        )
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            self._proposal(self._screen(picking, candidate), declare=False)
        self.assertFalse(picking.wms_alternative_proposal_ids)

    def test_moved_recorded_stock_needs_manager_correction_before_proof(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "RETURN-SLOT-567"
        wizard = self._return_wizard(proposal)
        other = self.env["stock.location"].create({
            "name": "Recorded elsewhere 567", "usage": "internal",
            "location_id": self.stock.id,
        })
        quant = original.quant_ids.filtered(lambda item: item.quantity > 0)
        self.env.cr.execute(
            "UPDATE stock_quant SET location_id = %s WHERE id = %s",
            [other.id, quant.id],
        )
        self.env.invalidate_all()
        with self.assertRaisesRegex(UserError, "stock manager"):
            wizard.action_declare_never_moved()
        self.assertFalse(proposal.physical_move_declaration)
        wizard.action_declare_needs_return()
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        with self.assertRaisesRegex(UserError, "stock manager"):
            wizard.action_confirm_return()
        self.assertFalse(proposal.return_proved_by_id)
        self.assertEqual(original.quant_ids.location_id, other)
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()

    def test_return_proof_rejects_rpc_fields_and_unauthorized_role(self):
        self.picking_type_out.wms_alternative_approval = True
        _picking, _original, candidate = self._picking()
        proposal = self._proposal(self._screen(_picking, candidate), declare=False)
        with self.assertRaises(AccessError):
            proposal.write({"physical_move_declaration": "never_moved"})
        with self.assertRaises(AccessError):
            proposal.write({"return_proved_by_id": self.operator.id})
        stock_only = self.env["res.users"].create({
            "name": "Return stock only", "login": "return.stock.only",
            "group_ids": [Command.set([
                self.env.ref("stock.group_stock_user").id,
            ])],
        })
        with self.assertRaises(AccessError):
            proposal.with_user(stock_only).action_open_return_proof()
        wizard = self._return_wizard(proposal)
        with self.assertRaises(AccessError):
            wizard.with_user(stock_only).action_declare_never_moved()
        self.assertFalse(proposal.physical_move_declaration)

    def test_final_execution_and_delivery_note_reject_missing_approved_chain_proof(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        # Model a historical or corrupted approved row. The final backstops
        # must fail even when approval itself was performed correctly earlier.
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal SET "
            "physical_move_declaration = NULL WHERE id = %s",
            [proposal.id],
        )
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            picking.with_context(skip_backorder=True).button_validate()
        with self.assertRaises(UserError):
            picking._action_done()
        with self.assertRaises(UserError):
            self._render_final_delivery_note(picking)
        self.assertNotEqual(picking.state, "done")

    def test_return_declaration_cannot_come_from_personal_defaults(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        screen = self._screen(picking, candidate).with_context(
            default_physical_move_declaration="never_moved",
            default_return_declared_by_id=self.operator.id,
            default_return_proved_datetime=fields.Datetime.now(),
            default_original_count_started=True,
            default_original_reservation_released=True,
        )
        proposal = self._proposal(screen, declare=False)
        self.assertFalse(proposal.physical_move_declaration)
        self.assertFalse(proposal.return_declared_by_id)
        self.assertFalse(proposal.return_proved_datetime)
        self.assertFalse(proposal.original_count_started)
        self.assertFalse(proposal.original_reservation_released)
        with self.assertRaises(AccessError):
            proposal.with_user(self.operator).write({"original_count_started": True})

    def test_delivery_proof_snapshot_rejects_client_defaults_and_write(self):
        with self.assertRaises(AccessError):
            self.env["stock.picking"].with_user(self.operator).with_context(
                default_wms_alternative_return_proof_snapshot={"rows": []},
            ).create({
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })
        picking, _original, _candidate = self._picking()
        with self.assertRaises(AccessError):
            picking.with_user(self.operator).write({
                "wms_alternative_return_proof_snapshot": {"rows": []},
            })

    def test_stock_changed_after_return_scan_blocks_reservation_release(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate), declare=False)
        proposal.original_location_id.barcode = "RETURN-SLOT-STALE"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        other = self.env["stock.location"].create({
            "name": "Recorded stale 567", "usage": "internal",
            "location_id": self.stock.id,
        })
        quant = original.quant_ids.filtered(lambda item: item.quantity > 0)
        self.env.cr.execute(
            "UPDATE stock_quant SET location_id = %s WHERE id = %s",
            [other.id, quant.id],
        )
        self.env.invalidate_all()
        with self.assertRaisesRegex(UserError, "stock manager"):
            proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(proposal.state, "pending")
        self.assertEqual(picking.move_line_ids.package_id, original)

    def test_departure_checks_every_approved_replacement_in_chain(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, second = self._picking()
        first = self._proposal(self._screen(picking, second))
        first.with_user(self.coordinator).action_approve()
        third_pallet = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-C",
        )
        third_pallet.package_id.quant_ids.owner_id = self.alpha
        next_proposal = self._proposal(self._screen(picking, third_pallet.package_id))
        next_proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(first.state, "superseded")
        self.assertEqual(next_proposal.state, "approved")
        self.assertTrue(first.decided_datetime)
        self.assertEqual(
            self._render_final_delivery_note(picking).count(b"Never moved"), 2
        )
        self.env.cr.execute(
            "UPDATE wms_alternative_pallet_proposal SET "
            "physical_move_declaration = NULL WHERE id = %s",
            [first.id],
        )
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            picking._wms_check_alternative_return_proof()

    def test_proposal_decision_reassigns_before_count_and_scan_records_trace(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, proposed)
        self.assertFalse(screen.action_confirm())
        self.assertEqual(picking.move_line_ids.package_id, original)
        proposal = self._proposal(screen)
        self.assertEqual(proposal.state, "pending")
        self.assertEqual(proposal.original_package_id, original)
        self.assertEqual(proposal.proposed_package_id, proposed)
        self.assertEqual(proposal.proposed_by_id, self.operator)
        self.assertEqual(proposal.original_location_id, original.quant_ids.location_id)
        self.assertTrue(proposal.original_stock_snapshot["quants"])
        self.assertTrue(proposal.proposed_stock_snapshot["lots"])
        self.assertFalse(any(picking.move_line_ids.mapped("qty_picked")))
        self.assertFalse(screen.action_confirm())
        with self.assertRaises(AccessError):
            proposal.with_user(self.operator).action_approve()
        proposal.with_user(self.coordinator).action_approve()
        proposal.with_user(self.coordinator).action_approve()  # idempotent retry
        self.assertEqual(proposal.state, "approved")
        self.assertEqual(picking.move_line_ids.package_id, proposed)
        self.assertFalse(picking.move_line_ids.qty_picked)
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        lines = picking.move_line_ids.filtered(lambda line: line.package_id == proposed)
        self.assertTrue(lines.barcode_scanned)
        self.assertEqual(lines.wms_swap_replaced_package_id, original)

    def test_approved_proposal_needs_no_second_swap_approval(self):
        self.picking_type_out.wms_swap_approval_required = True
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, proposed)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        lines = picking.move_line_ids.filtered(lambda line: line.package_id == proposed)
        self.assertEqual(lines.wms_swap_replaced_package_id, original)
        self.assertFalse(lines.wms_swap_approval_state)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")

    def test_refusal_is_audited_and_does_not_count(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, proposed)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_refuse()
        self.assertEqual(proposal.state, "refused")
        self.assertEqual(proposal.decided_by_id, self.coordinator)
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertFalse(screen.action_confirm())
        proposal.with_user(self.coordinator).action_refuse()  # idempotent retry
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()

    def test_conforming_policy_on_pallet_completes_the_outgoing_transfer(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        self.assertEqual(screen.package_id, original)
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(picking.move_line_ids.mapped("qty_picked")), 30)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")

    def test_approved_alternative_completes_the_outgoing_transfer(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(picking.move_line_ids.mapped("qty_picked")), 30)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")

    def test_ownerless_quant_conforming_pallet_completes(self):
        for pallet in self.pallets:
            pallet.package_id.quant_ids.owner_id = False
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        self.assertFalse(original.quant_ids.owner_id)
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        with self.assertRaises(AccessError):
            picking.move_line_ids.write({"owner_id": self.alpha.id})
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.move_line_ids.owner_id)
        self.assertEqual(original.wms_pallet_id.owner_id, self.alpha)

    def test_ownerless_quant_approved_pallet_completes(self):
        for pallet in self.pallets:
            pallet.package_id.quant_ids.owner_id = False
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.move_line_ids.owner_id)
        self.assertEqual(candidate.wms_pallet_id.owner_id, self.alpha)

    def _contact_owned_pallet_completes(self, approved):
        contact = self.env["res.partner"].create({
            "name": "Alternative stock contact", "parent_id": self.alpha.id,
        })
        self.assertEqual(contact.commercial_partner_id, self.alpha)
        for pallet in self.pallets:
            pallet.package_id.quant_ids.owner_id = contact
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        package = candidate if approved else original
        source = package.quant_ids.location_id
        if approved:
            screen = self._screen(picking, candidate)
            self._proposal(screen).with_user(self.coordinator).action_approve()
        else:
            action = picking.with_user(self.operator).action_barcode_scan()
            screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
                self.operator
            ).browse(action["res_id"])
            screen.product_id = self.product
            screen.location_id = source
            screen.barcode = package.name
            self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(picking.move_line_ids.owner_id, contact)
        with self.assertRaises(AccessError):
            picking.move_line_ids.write({"owner_id": self.alpha.id})
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.move_line_ids.owner_id, contact)
        source_quants = package.quant_ids.filtered(
            lambda quant: quant.location_id == source and quant.owner_id == contact
        )
        destination_quants = package.quant_ids.filtered(
            lambda quant: quant.location_id == self.customer_loc
            and quant.owner_id == contact
        )
        self.assertEqual(sum(source_quants.mapped("quantity")), 0)
        self.assertEqual(sum(destination_quants.mapped("quantity")), 30)

    def test_contact_owned_conforming_pallet_completes(self):
        self._contact_owned_pallet_completes(approved=False)

    def test_contact_owned_approved_pallet_completes(self):
        self._contact_owned_pallet_completes(approved=True)

    def test_enabling_policy_does_not_bind_non_3pl_existing_reservations(self):
        self.picking_type_out.company_id.wms_3pl = False
        picking, _original, _candidate = self._picking()
        self.assertFalse(picking.wms_alternative_plan_bound)
        self.picking_type_out.wms_alternative_approval = True
        self.assertFalse(picking.wms_alternative_plan_bound)
        self.assertFalse(any(picking.move_ids.mapped("wms_alternative_plan_snapshot")))
        self.assertFalse(picking._wms_exit_scan_required())

    def test_approved_alternative_with_move_units_completes_barcode_exit(self):
        self.product.uom_id = self.env.ref("uom.product_uom_dozen")
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking(
            move_uom=self.env.ref("uom.product_uom_unit")
        )
        self.assertEqual(picking.move_ids.product_uom_qty, 360)
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen)
        self.assertEqual(proposal.quantity, 30)
        proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(picking.move_line_ids.package_id, candidate)
        self.assertEqual(sum(picking.move_line_ids.mapped("quantity_product_uom")), 30)
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        wizard = self.env["wiz.candidate.picking"].with_user(self.operator).create({
            "wiz_barcode_id": screen.id, "picking_id": picking.id,
        })
        wizard.with_context(
            picking_id=picking.id, skip_backorder=True
        ).action_validate_picking()
        self.assertEqual(picking.state, "done")

    def test_explicit_eligible_package_is_limited_to_the_caller_recordset(self):
        package = self.env["stock.package"].create({"name": "ALT-LOCK-B-565"})
        outside = self.env["stock.package"].create({"name": "ALT-LOCK-OUT-565"})
        self.assertFalse(package.company_id)
        self.assertFalse(outside.company_id)

        def versions():
            self.env.cr.execute(
                "SELECT id, ctid::text FROM stock_package WHERE id = ANY(%s)",
                [[package.id, outside.id]],
            )
            return dict(self.env.cr.fetchall())

        before = versions()
        package._wms_lock_alternative_packages()
        self.assertEqual(versions(), before)
        package._wms_lock_alternative_packages(additional_eligible=outside)
        self.assertEqual(versions(), before)
        package._wms_lock_alternative_packages(
            additional_eligible=package | outside
        )
        after = versions()
        self.assertNotEqual(after[package.id], before[package.id])
        self.assertEqual(after[outside.id], before[outside.id])

    def _barcode_candidate_validates(self, approved):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        package = candidate if approved else original
        if approved:
            screen = self._screen(picking, candidate)
            self._proposal(screen).with_user(self.coordinator).action_approve()
        else:
            action = picking.with_user(self.operator).action_barcode_scan()
            screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
                self.operator
            ).browse(action["res_id"])
            screen.product_id = self.product
            screen.location_id = package.quant_ids.location_id
            screen.barcode = package.name
            self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        candidate_wizard = self.env["wiz.candidate.picking"].with_user(
            self.operator
        ).create({"wiz_barcode_id": screen.id, "picking_id": picking.id})
        candidate_wizard.with_context(
            picking_id=picking.id, skip_backorder=True
        ).action_validate_picking()
        self.assertEqual(picking.state, "done")

    def test_barcode_candidate_validates_conforming_pallet(self):
        self._barcode_candidate_validates(approved=False)

    def test_barcode_candidate_validates_approved_pallet(self):
        self._barcode_candidate_validates(approved=True)

    def test_barcode_candidate_partial_scan_keeps_native_backorder(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 20
        self.assertTrue(screen.action_confirm(), screen.message)
        candidate_wizard = self.env["wiz.candidate.picking"].with_user(
            self.operator
        ).create({"wiz_barcode_id": screen.id, "picking_id": picking.id})
        result = candidate_wizard.with_context(
            picking_id=picking.id
        ).action_validate_picking()
        if picking.state != "done":
            action = result[1]
            Form(self.env[action["res_model"]].with_context(**action["context"])).save().process()
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 10)

    def test_bound_two_pallet_exit_can_create_a_native_backorder(self):
        self.picking_type_out.wms_alternative_approval = True
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(len(picking.move_line_ids.package_id), 2)
        self.assertTrue(picking.wms_alternative_plan_bound)
        package = picking.move_line_ids.package_id[0]
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = package.quant_ids.location_id
        screen.barcode = package.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertTrue(picking.button_validate())
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 30)

    def test_approved_proposal_follows_its_move_to_native_backorder(self):
        for item in self.alpha_pallets_a:
            item.package_id.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": qty,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }) for product, qty in ((self.product_a, 50), (self.product, 30))],
        })
        picking.action_confirm()
        picking.action_assign()
        first = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_a
        ).package_id
        self.assertEqual(len(first), 1)
        self.picking_type_out.wms_alternative_approval = True
        second_lines = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product
        )
        original = second_lines.package_id
        proposed = next(
            pallet.package_id for pallet in self.pallets if pallet.package_id != original
        )
        proposal = self._proposal(self._screen(picking, proposed))
        proposal.with_user(self.coordinator).action_approve()

        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product_a
        screen.location_id = first.quant_ids.location_id
        screen.barcode = first.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertTrue(picking.button_validate())
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(proposal.move_id.picking_id, backorder)
        self.assertIn(proposal, backorder._wms_active_alternative_proposals())
        self.assertEqual(backorder.move_line_ids.package_id, proposed)
        backorder.action_assign()
        self.assertEqual(backorder.move_line_ids.package_id, proposed)
        action = backorder.with_user(self.operator).action_barcode_scan()
        backorder_screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        backorder_screen.product_id = self.product
        backorder_screen.location_id = proposed.quant_ids.location_id
        backorder_screen.barcode = proposed.name
        self.assertTrue(backorder_screen.process_barcode_package_id())
        backorder_screen.product_qty = 30
        self.assertTrue(backorder_screen.action_confirm(), backorder_screen.message)
        taken = backorder.move_line_ids.filtered(
            lambda line: line.package_id == proposed and line.qty_picked
        )
        self.assertEqual(taken.wms_swap_replaced_package_id, original)
        self.assertEqual(taken.wms_swap_reason, proposal.observation)

    def test_alternative_pallets_tab_available_on_backorder(self):
        """A native backorder keeps the approved alternative by move_id.picking_id,
        not by the proposal's original picking_id. The tab and its button must
        stay available there, gated on the same relationship-aware criterion the
        action searches, not on the (empty) one2many inverse."""
        for item in self.alpha_pallets_a:
            item.package_id.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": qty,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }) for product, qty in ((self.product_a, 50), (self.product, 30))],
        })
        picking.action_confirm()
        picking.action_assign()
        first = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_a
        ).package_id
        self.picking_type_out.wms_alternative_approval = True
        original = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product
        ).package_id
        proposed = next(
            pallet.package_id for pallet in self.pallets
            if pallet.package_id != original
        )
        proposal = self._proposal(self._screen(picking, proposed))
        proposal.with_user(self.coordinator).action_approve()
        # Deliver the first product in full: the approved, uncounted alternative
        # moves to a native backorder while the first product leaves.
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product_a
        screen.location_id = first.quant_ids.location_id
        screen.barcode = first.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertTrue(picking.button_validate())
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(proposal.move_id.picking_id, backorder)
        # The one2many (inverse picking_id) is empty here: gating on it hides
        # the tab. The action instead finds the proposal by both relationships.
        self.assertFalse(backorder.wms_alternative_proposal_ids)
        self.assertIn(proposal, self.env["wms.alternative.pallet.proposal"].search([
            "|", ("picking_id", "=", backorder.id),
            ("move_id.picking_id", "=", backorder.id),
        ]))
        # View-arch: the page is gated on the relationship-aware flag, and the
        # flag is present in the arch so its modifier can be evaluated.
        arch = etree.fromstring(self.env["stock.picking"].get_view(
            self.env.ref("stock.view_picking_form").id, "form")["arch"])
        pages = arch.xpath("//page[@name='wms_alternative_pallets']")
        self.assertEqual(len(pages), 1)
        condition = pages[0].get("invisible") or ""
        self.assertIn("wms_alternative_proposals_available", condition)
        self.assertNotIn("not wms_alternative_proposal_ids", condition)
        self.assertTrue(arch.xpath(
            "//field[@name='wms_alternative_proposals_available']"))
        # Data: the computed flag is True on the backorder, so the tab shows.
        self.assertTrue(backorder.wms_alternative_proposals_available)

    def test_barcode_validation_keeps_approved_uncounted_reservation(self):
        """The barcode screen's quantity=0 write must not release an approved
        but wholly uncounted pallet: the native backorder keeps B's reservation,
        instead of re-reserving the freed original pallet (which the ordinary
        button_validate path does not exercise)."""
        for item in self.alpha_pallets_a:
            item.package_id.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": product.id,
                "product_uom_qty": qty,
                "uom_id": product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            }) for product, qty in ((self.product_a, 50), (self.product, 30))],
        })
        picking.action_confirm()
        picking.action_assign()
        first = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_a
        ).package_id
        self.assertEqual(len(first), 1)
        self.picking_type_out.wms_alternative_approval = True
        original = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product
        ).package_id
        proposed = next(
            pallet.package_id for pallet in self.pallets
            if pallet.package_id != original
        )
        proposal = self._proposal(self._screen(picking, proposed))
        proposal.with_user(self.coordinator).action_approve()
        # Fully scan the first product's pallet, leaving B wholly uncounted.
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product_a
        screen.location_id = first.quant_ids.location_id
        screen.barcode = first.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        # Validate through the BARCODE screen, not ordinary button_validate().
        candidate_wizard = self.env["wiz.candidate.picking"].with_user(
            self.operator
        ).create({"wiz_barcode_id": screen.id, "picking_id": picking.id})
        result = candidate_wizard.with_context(
            picking_id=picking.id
        ).action_validate_picking()
        if picking.state != "done":
            backorder_action = result[1]
            Form(self.env[backorder_action["res_model"]].with_context(
                **backorder_action["context"]
            )).save().process()
        self.assertEqual(picking.state, "done")
        backorder = picking.backorder_ids
        self.assertEqual(len(backorder), 1)
        self.assertEqual(proposal.move_id.picking_id, backorder)
        self.assertEqual(backorder.move_line_ids.package_id, proposed)

    def test_manual_split_preserves_unproposed_pallet_plan(self):
        product = self._make_product("Split cartons", "ALT-SPLIT-565")
        pallet = self._make_pallet(
            product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-SPLIT-A",
        ).package_id
        pallet.quant_ids.owner_id = self.alpha
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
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
        self.picking_type_out.wms_alternative_approval = True
        move = picking.move_ids
        self.assertTrue(move.wms_alternative_plan_snapshot)
        self.assertEqual(move.quantity, 30)
        action = picking.action_split_transfer()
        backorder = self.env["stock.picking"].browse(action["res_id"])
        self.assertEqual(move.product_uom_qty, 30)
        self.assertEqual(backorder.move_ids.product_uom_qty, 10)
        self.assertEqual(move._wms_current_alternative_plan(), move.wms_alternative_plan_snapshot)
        self.assertEqual(move.move_line_ids.package_id, pallet)

    def test_missing_photo_and_direct_forgery_are_rejected(self):
        picking, _original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, proposed)
        screen.wms_alternative_photo = False
        with self.assertRaises(UserError):
            screen.action_wms_propose_alternative()
        image = BytesIO()
        Image.new("RGB", (2, 2), "red").save(image, format="PNG")
        screen.wms_alternative_photo = base64.b64encode(image.getvalue()).decode()
        proposal = self._proposal(screen)
        with self.assertRaises(AccessError):
            proposal.with_user(self.operator).write({"state": "approved"})
        with self.assertRaises(AccessError):
            proposal.with_user(self.operator).with_context(
                _wms_scan_enforce_alternative_write=True
            ).write({"state": "approved"})
        with self.assertRaises(AccessError):
            proposal.with_user(self.operator).copy()
        with self.assertRaises(AccessError):
            self.env["wms.alternative.pallet.proposal"].with_user(
                self.operator
            ).create({"picking_id": picking.id})

    def test_personal_defaults_cannot_attribute_an_undecided_proposal(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        self.env["ir.default"].set(
            "wms.alternative.pallet.proposal", "decided_by_id",
            self.coordinator.id, user_id=self.operator.id,
        )
        self.env["ir.default"].set(
            "wms.alternative.pallet.proposal", "decided_datetime",
            "2026-11-15 10:00:00", user_id=self.operator.id,
        )
        proposal = self._proposal(self._screen(picking, candidate))
        self.assertEqual(proposal.state, "pending")
        self.assertFalse(proposal.decided_by_id)
        self.assertFalse(proposal.decided_datetime)

    def test_coordinator_cannot_decide_own_proposal(self):
        picking, _original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(self._screen(picking, proposed, self.coordinator))
        with self.assertRaises(AccessError):
            proposal.with_user(self.coordinator).action_approve()

    def test_client_imposed_number_never_qualifies_for_proposal(self):
        original = self.pallets[0]
        original.name = "CLIENT-IMPOSED-565"
        request = self._make_request(strategy="palette_precise", pallet=original)
        self._import(request, [list(HEADER), [
            "REF-565", self.product.default_code, "Article", 30,
            "carton", original.name, "", "",
        ]])
        picking = request.action_generate_picking()
        self.assertEqual(picking.move_ids.wms_restrict_pallet_id, original)
        proposed = self.pallets[1].package_id
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, proposed)
        with self.assertRaisesRegex(UserError, "named by the client"):
            screen.action_wms_propose_alternative()
        self.assertEqual(picking.move_line_ids.package_id, original.package_id)

    def test_request_lines_are_frozen_with_the_proposal(self):
        request = self._make_request(strategy="fifo")
        self._import(request, [list(HEADER), [
            "REF-LINE-565", self.product.default_code, "Article", 30,
            "carton", "", "", "",
        ]])
        picking = request.action_generate_picking()
        original = picking.move_line_ids.package_id
        proposed = next(
            pallet.package_id for pallet in self.pallets
            if pallet.package_id != original
        )
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(self._screen(picking, proposed))
        self.assertEqual(proposal.request_line_ids, request.line_ids)
        self.assertEqual(
            proposal.request_line_snapshot[0]["client_ref"], "REF-LINE-565"
        )
        self.assertEqual(proposal.request_line_snapshot[0]["quantity"], 30)
        before = proposal.request_line_snapshot
        proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(proposal.request_line_snapshot, before)

    def test_changed_stock_and_competing_reservation_leave_original_intact(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(self._screen(picking, proposed))
        another_picking, another_reserved, _ = self._picking()
        self.assertEqual(another_reserved, proposed)
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(proposal.state, "pending")
        self.assertEqual(picking.move_line_ids.package_id, original)
        another_picking.action_cancel()
        pallet = proposed.wms_pallet_id
        pallet.lot_line_ids.expiry_date = date(2027, 6, 1)
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(picking.move_line_ids.package_id, original)
        pallet.lot_line_ids.expiry_date = date(2027, 5, 1)
        another_lot = self.env["stock.lot"].create({
            "name": "LOT-ALT-565", "product_id": self.product.id,
        })
        proposed.quant_ids.sudo().write({"lot_id": another_lot.id})
        with self.assertRaises(UserError):
            proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(picking.move_line_ids.package_id, original)

    def test_only_stock_manager_can_enable_policy(self):
        with self.assertRaises(AccessError):
            self.picking_type_out.with_user(self.operator).write({
                "wms_alternative_approval": True,
            })
        self.assertFalse(self.picking_type_out.wms_alternative_approval)

    def test_policy_needs_blocking_scan_and_corrupt_setting_cannot_bypass(self):
        self.picking_type_out.wms_scan_required = False
        with self.assertRaises(UserError):
            self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.wms_scan_required = True
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        self.env.cr.execute(
            "UPDATE stock_picking_type SET wms_scan_required = false WHERE id = %s",
            [self.picking_type_out.id],
        )
        self.picking_type_out.invalidate_recordset(["wms_scan_required"])
        screen = self._screen(picking, proposed)
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertFalse(picking.move_line_ids.qty_picked)

    def test_opted_in_batched_transfer_rejects_alternative(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        self.env["stock.picking.batch"].create({
            "picking_ids": [Command.set(picking.ids)],
        })
        screen = self._screen(picking, proposed)
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertIn("batch", screen.message.lower())
        with self.assertRaises(UserError):
            screen.action_wms_propose_alternative()
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertFalse(picking.move_line_ids.qty_picked)

    def test_shared_batch_screen_rejects_alternative(self):
        picking, _original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        batch = self.env["stock.picking.batch"].create({
            "picking_ids": [Command.set(picking.ids)],
        })
        action = batch.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        card = screen.todo_line_ids.filtered(
            lambda todo: picking in (
                todo.stock_move_ids | todo.line_ids.move_id
            ).picking_id
        )
        screen.determine_todo_action(forced_todo_line=card)
        screen._barcode_scanned = proposed.wms_pallet_id.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, proposed, screen.message)
        screen.wms_swap_reason = "Motif ancien"
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertIn("batch", screen.message.lower())
        self.assertFalse(picking.move_line_ids.qty_picked)

    def test_pending_or_approved_proposal_cannot_join_a_batch(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        batch = self.env["stock.picking.batch"].create({})
        with self.assertRaisesRegex(AccessError, "batch"):
            batch.write({"picking_ids": [Command.set(picking.ids)]})
        self.assertFalse(picking.batch_id)
        proposal.with_user(self.coordinator).action_approve()
        with self.assertRaisesRegex(AccessError, "batch"):
            picking.write({"batch_id": batch.id})
        self.assertFalse(picking.batch_id)

    def test_legacy_batched_approval_rechecks_expiry_before_count(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        proposal.with_user(self.coordinator).action_approve()
        batch = self.env["stock.picking.batch"].create({})
        # Model an already-attached historic record so the scan still fails
        # closed if a preexisting database contains one.
        self.env.cr.execute(
            "UPDATE stock_picking SET batch_id = %s WHERE id = %s",
            [batch.id, picking.id],
        )
        self.env.invalidate_all()
        candidate.wms_pallet_id.lot_line_ids.write({
            "expiry_date": date(2027, 6, 1),
        })
        action = batch.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = candidate.quant_ids.location_id
        screen.barcode = candidate.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertFalse(any(picking.move_line_ids.mapped("qty_picked")))
        self.assertFalse(any(picking.move_line_ids.mapped("wms_swap_replaced_package_id")))

    def test_approved_proposal_freezes_precise_pallet_strategy(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        proposal.with_user(self.coordinator).action_approve()
        with self.assertRaisesRegex(AccessError, "pallet"):
            picking.write({
                "wms_picking_strategy": "palette_precise",
                "wms_picking_strategy_pallet_id": original.wms_pallet_id.id,
            })
        self.assertNotEqual(picking.wms_picking_strategy, "palette_precise")

    def test_approved_scan_rechecks_historic_precise_pallet_change(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        proposal = self._proposal(self._screen(picking, candidate))
        proposal.with_user(self.coordinator).action_approve()
        self.env.cr.execute(
            "UPDATE stock_picking SET wms_picking_strategy = %s, "
            "wms_picking_strategy_pallet_id = %s WHERE id = %s",
            ["palette_precise", original.wms_pallet_id.id, picking.id],
        )
        self.env.invalidate_all()
        with self.assertRaises(UserError):
            proposal._wms_validate_approved_for_scan()
        self.assertFalse(any(picking.move_line_ids.mapped("qty_picked")))

    def test_unguided_batch_without_card_rejects_free_pallet(self):
        picking, original, candidate = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.barcode_option_group_id.barcode_guided_mode = False
        batch = self.env["stock.picking.batch"].create({
            "picking_ids": [Command.set(picking.ids)],
        })
        action = batch.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        self.assertFalse(screen.todo_line_id)
        screen.product_id = self.product
        screen.location_id = candidate.quant_ids.location_id
        screen._barcode_scanned = candidate.wms_pallet_id.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, candidate, screen.message)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertIn("batch", screen.message.lower())
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertFalse(any(picking.move_line_ids.mapped("qty_picked")))

    def test_unguided_batch_keeps_its_reserved_pallet(self):
        picking, original, _candidate = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        self.picking_type_out.barcode_option_group_id.barcode_guided_mode = False
        batch = self.env["stock.picking.batch"].create({
            "picking_ids": [Command.set(picking.ids)],
        })
        action = batch.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        self.assertFalse(screen.todo_line_id)
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        self.assertEqual(screen.package_id, original)
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(picking.move_line_ids.mapped("qty_picked")), 30)

    def _partly_reserved_batch_screen(self, mixed_units=False):
        if mixed_units:
            dozen = self.env.ref("uom.product_uom_dozen")
            self.product.uom_id = dozen
        first, original, other = self._picking()
        if not mixed_units:
            self.picking_type_out.wms_alternative_approval = True
        second = self.env["stock.picking"].create({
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
                "wms_restrict_pallet_id": other.wms_pallet_id.id,
            })],
        })
        second.action_confirm()
        second.action_assign()
        self.assertEqual(second.move_line_ids.package_id, other)
        if mixed_units:
            second.move_line_ids.write({
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                "quantity": 120,
            })
            self.assertEqual(second.move_line_ids.quantity_product_uom, 10)
            self.assertFalse(second.move_line_ids.qty_picked)
            self.picking_type_out.wms_alternative_approval = True
        self.assertEqual(sum(second.move_line_ids.mapped("quantity_product_uom")), 10)
        batch = self.env["stock.picking.batch"].create({
            "picking_ids": [Command.set((first | second).ids)],
        })
        action = batch.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = other.quant_ids.location_id
        screen.barcode = other.name
        self.assertTrue(screen.process_barcode_package_id())
        self.assertEqual(screen.package_id, other)
        return screen, first, second, original, other

    def test_partly_reserved_batch_cannot_spill_to_other_transfer(self):
        screen, first, second, original, other = self._partly_reserved_batch_screen()
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertIn("batch", screen.message.lower())
        self.assertEqual(first.move_line_ids.package_id, original)
        self.assertFalse(first.move_line_ids.filtered(lambda line: line.package_id == other))
        self.assertFalse(any((first | second).move_line_ids.mapped("qty_picked")))

    def test_partly_reserved_batch_can_count_only_its_planned_ten(self):
        screen, first, second, original, other = self._partly_reserved_batch_screen()
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(first.move_line_ids.package_id, original)
        self.assertEqual(sum(second.move_line_ids.mapped("qty_picked")), 10)

    def test_mixed_unit_batch_can_count_the_remaining_dozen(self):
        screen, first, second, original, _other = self._partly_reserved_batch_screen(
            mixed_units=True
        )
        screen.product_uom_id = self.env.ref("uom.product_uom_dozen")
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(second.move_line_ids.qty_picked, 12)
        screen.product_id = self.product
        screen.location_id = second.move_line_ids.location_id
        screen.barcode = second.move_line_ids.package_id.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_uom_id = self.env.ref("uom.product_uom_dozen")
        screen.product_qty = 1
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(second.move_line_ids.qty_picked, 24)
        self.assertEqual(first.move_line_ids.package_id, original)

    def test_batch_backend_cannot_spill_past_the_plan_when_ui_is_bypassed(self):
        screen, first, second, original, other = self._partly_reserved_batch_screen()
        screen.product_qty = 30
        with self.assertRaisesRegex(AccessError, "approved plan"):
            screen._process_stock_move_line()
        self.assertEqual(first.move_line_ids.package_id, original)
        self.assertFalse(first.move_line_ids.filtered(lambda line: line.package_id == other))
        self.assertFalse(any((first | second).move_line_ids.mapped("qty_picked")))

    def test_two_pickings_on_one_batch_card_reject_free_pallet(self):
        first, _first_original, _ = self._picking()
        second, _second_original, _ = self._picking()
        candidate = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-BATCH-565",
        ).package_id
        candidate.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_alternative_approval = True
        pickings = first | second
        batch = self.env["stock.picking.batch"].create({
            "picking_ids": [Command.set(pickings.ids)],
        })
        action = batch.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        self.assertEqual(
            (screen.todo_line_id.stock_move_ids | screen.todo_line_id.line_ids.move_id)
            .picking_id, pickings,
        )
        screen._barcode_scanned = candidate.wms_pallet_id.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, candidate, screen.message)
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertIn("batch", screen.message.lower())
        self.assertFalse(any(pickings.move_line_ids.mapped("qty_picked")))

    def test_policy_off_card_keeps_legacy_swap_in_mixed_batch(self):
        protected, _protected_original, _ = self._picking()
        other_product = self._make_product("Other alternative", "ALT-OFF-565")
        other_original = self._make_pallet(
            other_product, 30, owner=self.alpha, name="ALT-OFF-A-565"
        ).package_id
        other_original.quant_ids.owner_id = self.alpha
        other = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": other_product.id,
                "product_uom_qty": 30,
                "uom_id": other_product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        other.action_confirm()
        other.action_assign()
        other_candidate = self._make_pallet(
            other_product, 30, owner=self.alpha, name="ALT-OFF-B-565"
        ).package_id
        other_candidate.quant_ids.owner_id = self.alpha
        off_type = self.picking_type_out.copy({
            "name": "Alternative off 565", "sequence_code": "ALTOFF565",
            "wms_alternative_approval": False,
        })
        batch = self.env["stock.picking.batch"].create({
            "picking_ids": [Command.set((protected | other).ids)],
        })
        other.picking_type_id = off_type
        self.picking_type_out.wms_alternative_approval = True
        action = batch.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        card = screen.todo_line_ids.filtered(
            lambda todo: other in (
                todo.stock_move_ids | todo.line_ids.move_id
            ).picking_id
        )
        self.assertEqual(len(card), 1)
        screen.determine_todo_action(forced_todo_line=card)
        screen._barcode_scanned = other_candidate.wms_pallet_id.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, other_candidate, screen.message)
        screen.wms_swap_reason = "Legacy swap"
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(sum(other.move_line_ids.mapped("qty_picked")), 30)
        self.assertFalse(any(protected.move_line_ids.mapped("qty_picked")))

    def test_direct_reservation_rewrite_and_recreate_are_rejected(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        line = picking.move_line_ids
        with self.assertRaises(AccessError):
            line.with_user(self.operator).write({
                "package_id": proposed.id,
                "result_package_id": proposed.id,
            })
        with self.assertRaises(AccessError):
            line.with_user(self.operator).with_context(
                _wms_alternative_reservation_capability="swap"
            ).write({"package_id": proposed.id})
        self.assertEqual(line.package_id, original)
        with self.assertRaises(AccessError):
            line.with_user(self.operator).unlink()
        with self.assertRaises(AccessError):
            picking.with_user(self.operator).do_unreserve()
        with self.assertRaises(AccessError):
            self.env["stock.move.line"].with_user(self.operator).create({
                "move_id": picking.move_ids.id,
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "quantity": 30,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "package_id": proposed.id,
            })
        self.assertEqual(picking.move_line_ids.package_id, original)
        other_picking, _other_original, _ = self._picking()
        with self.assertRaises(AccessError):
            line.with_user(self.operator).write({
                "move_id": other_picking.move_ids.id,
                "picking_id": other_picking.id,
            })

    def test_rpc_default_move_and_quant_cannot_insert_an_alternative(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        candidate_quant = proposed.quant_ids.filtered(
            lambda quant: quant.product_id == self.product
        )
        self.assertEqual(len(candidate_quant), 1)
        with self.assertRaisesRegex(AccessError, "planned pallet reservation"):
            self.env["stock.move.line"].with_user(self.operator).with_context(
                default_move_id=picking.move_ids.id,
                default_quant_id=candidate_quant.id,
            ).create({
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "quantity": 30,
                "location_id": candidate_quant.location_id.id,
                "location_dest_id": self.customer_loc.id,
                "package_id": proposed.id,
                "owner_id": self.alpha.id,
                "company_id": picking.company_id.id,
            })
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertFalse(self.env["stock.move.line"].search([
            ("move_id", "=", picking.move_ids.id),
            ("package_id", "=", proposed.id),
        ]))

    def test_rpc_default_picking_and_quant_cannot_insert_an_alternative(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        candidate_quant = proposed.quant_ids.filtered(
            lambda quant: quant.product_id == self.product
        )
        self.assertEqual(len(candidate_quant), 1)
        with self.assertRaisesRegex(AccessError, "planned pallet reservation"):
            self.env["stock.move.line"].with_user(self.operator).with_context(
                default_picking_id=picking.id,
                default_quant_id=candidate_quant.id,
            ).create({
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "quantity": 30,
                "location_id": candidate_quant.location_id.id,
                "location_dest_id": self.customer_loc.id,
                "package_id": proposed.id,
                "owner_id": self.alpha.id,
                "company_id": picking.company_id.id,
            })
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertFalse(self.env["stock.move.line"].search([
            ("picking_id", "=", picking.id),
            ("package_id", "=", proposed.id),
        ]))

    def test_personal_default_move_cannot_insert_an_alternative(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        self.env["ir.default"].set(
            "stock.move.line", "move_id", picking.move_ids.id,
            user_id=self.operator.id,
        )
        with self.assertRaisesRegex(AccessError, "planned pallet reservation"):
            self.env["stock.move.line"].with_user(self.operator).create({
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "quantity": 30,
                "location_id": proposed.quant_ids.location_id.id,
                "location_dest_id": self.customer_loc.id,
                "package_id": proposed.id,
                "owner_id": self.alpha.id,
                "company_id": picking.company_id.id,
            })
        self.assertEqual(picking.move_line_ids.package_id, original)

    def test_bulk_create_contradictory_links_rolls_back_every_line(self):
        picking, original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        off_type = self.picking_type_out.copy({
            "name": "Unprotected transfer type 565",
            "sequence_code": "OFF565",
            "wms_alternative_approval": False,
        })
        other = self.env["stock.picking"].create({
            "picking_type_id": off_type.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 30,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        common = {
            "product_id": self.product.id,
            "uom_id": self.product.uom_id.id,
            "location_id": proposed.quant_ids.location_id.id,
            "location_dest_id": self.customer_loc.id,
            "company_id": picking.company_id.id,
            "owner_id": self.alpha.id,
        }
        before = sum(proposed.quant_ids.mapped("reserved_quantity"))
        with self.assertRaisesRegex(AccessError, "planned pallet reservation"):
            self.env["stock.move.line"].with_user(self.operator).create([
                {**common, "move_id": other.move_ids.id,
                 "picking_id": other.id, "quantity": 0},
                {**common, "move_id": other.move_ids.id,
                 "picking_id": picking.id, "package_id": proposed.id,
                 "quantity": 30},
            ])
        self.assertFalse(other.move_line_ids)
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertEqual(sum(proposed.quant_ids.mapped("reserved_quantity")), before)

    def test_approved_swap_ignores_count_and_scan_context_defaults(self):
        picking, _original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(self._screen(picking, proposed))
        proposal.with_user(self.coordinator).with_context(
            default_qty_picked=30,
            default_barcode_scanned=True,
            default_barcode_scan_state="done",
        ).action_approve()
        lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == proposed
        )
        self.assertTrue(lines)
        self.assertFalse(any(lines.mapped("qty_picked")))
        self.assertFalse(any(lines.mapped("barcode_scanned")))

    def test_unplanned_draft_move_can_be_edited_and_merged(self):
        self.picking_type_out.wms_alternative_approval = True
        values = {
            "product_id": self.product.id,
            "product_uom_qty": 30,
            "uom_id": self.product.uom_id.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        }
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create(values), Command.create(values)],
        })
        self.assertFalse(any(picking.move_ids.mapped("wms_alternative_plan_snapshot")))
        self.assertFalse(any(picking.move_line_ids.mapped("quantity")), [
            (line.id, line.quantity, line.package_id.id)
            for line in picking.move_line_ids
        ])
        self.assertTrue(all(
            (line.picking_id or line.move_id.picking_id) == picking
            and not line.quantity and not line.qty_picked
            and not line.barcode_scanned
            and not line.move_id.wms_alternative_plan_snapshot
            for line in picking.move_ids.move_line_ids
        ), [
            (line.id, line.picking_id.id, line.move_id.picking_id.id,
             line.quantity, line.qty_picked, line.barcode_scanned,
             line.move_id.wms_alternative_plan_snapshot)
            for line in picking.move_ids.move_line_ids
        ])
        picking.move_ids[0].product_uom_qty = 30
        picking.action_confirm()
        self.assertEqual(len(picking.move_ids), 1)
        self.assertEqual(picking.move_ids.product_uom_qty, 60)

    def test_bound_plan_cannot_be_forged_or_reparented(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        move = picking.move_ids
        self.assertEqual(move.wms_alternative_plan_snapshot, [[original.id, 30]])
        with self.assertRaises(AccessError):
            move.with_user(self.operator).write({
                "wms_alternative_plan_snapshot": [],
            })
        with self.assertRaises(AccessError):
            move.with_user(self.operator).write({"product_uom_qty": 60})
        with self.assertRaises(AccessError):
            move.with_user(self.operator).write({
                "uom_id": self.env.ref("uom.product_uom_dozen").id,
            })
        with self.assertRaises(AccessError):
            picking.with_user(self.operator).write({
                "picking_type_id": self.picking_type_out.copy({
                    "name": "Alternate type 565", "sequence_code": "ALT565",
                    "wms_alternative_approval": False,
                }).id,
            })
        self.assertEqual(move.wms_alternative_plan_snapshot, [[original.id, 30]])

    def test_bound_plan_survives_policy_toggle(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, proposed = self._picking()
        self.assertEqual(picking.move_ids.wms_alternative_plan_snapshot, [[original.id, 30]])
        self.picking_type_out.wms_alternative_approval = False
        with self.assertRaises(UserError):
            self.picking_type_out.wms_scan_required = False
        screen = self._screen(picking, proposed)
        self.assertTrue(screen.wms_alternative_approval)
        self.assertFalse(screen.action_confirm())
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(picking.move_line_ids.package_id, proposed)

    def test_initial_assignment_and_cancellation_keep_working_with_policy(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _proposed = self._picking()
        self.assertEqual(picking.move_line_ids.package_id, original)
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")

    def test_cancel_and_revive_cannot_replan_to_another_pallet(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _proposed = self._picking()
        move = picking.move_ids
        picking.action_cancel()
        blocker, blocker_original, _ = self._picking()
        self.assertEqual(blocker_original, original)
        move.with_user(self.operator).write({"state": "confirmed"})
        with self.assertRaises((AccessError, UserError)):
            picking.with_user(self.operator).action_assign()
        self.assertNotIn(
            (self.pallets[0].package_id | self.pallets[1].package_id) - original,
            picking.move_line_ids.package_id,
        )
        self.assertEqual(blocker.move_line_ids.package_id, original)

    def test_cancel_and_revive_cannot_scan_an_unapproved_pallet(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, candidate = self._picking()
        picking.action_cancel()
        picking.move_ids.with_user(self.operator).write({"state": "assigned"})
        picking.with_user(self.operator).write({"state": "assigned"})
        candidate.quant_ids.location_id = self.stock
        screen = self._screen(picking, candidate)
        screen.product_qty = 30
        screen.location_id = self.stock
        self.assertFalse(screen.action_confirm())
        self.assertIn("planned pallet reservation", screen.message.lower())
        self.assertFalse(any(picking.move_line_ids.mapped("qty_picked")))
        self.assertEqual(picking.move_ids.wms_alternative_plan_snapshot, [[original.id, 30]])

    def test_retained_plan_requires_scan_after_both_type_flags_are_off(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        picking.action_cancel()
        self.picking_type_out.wms_alternative_approval = False
        self.picking_type_out.wms_scan_required = False
        picking.move_ids.with_user(self.operator).write({"state": "confirmed"})
        picking.with_user(self.operator).write({"state": "confirmed"})
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, original)
        with self.assertRaises(UserError):
            picking.with_context(skip_backorder=True).button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_quant_lot_write_takes_the_approval_package_mutex(self):
        self.picking_type_out.wms_alternative_approval = True
        _picking, _original, candidate = self._picking()
        lot = self.env["stock.lot"].create({
            "name": "ALT-QUANT-LOT-565", "product_id": self.product.id,
        })
        self.env.cr.execute(
            "SELECT ctid::text FROM stock_package WHERE id = %s", [candidate.id]
        )
        before = self.env.cr.fetchone()[0]
        candidate.quant_ids.write({"lot_id": lot.id})
        self.env.cr.execute(
            "SELECT ctid::text FROM stock_package WHERE id = %s", [candidate.id]
        )
        self.assertNotEqual(self.env.cr.fetchone()[0], before)

    def test_pallet_metadata_changes_take_the_approval_package_mutex(self):
        self.picking_type_out.wms_alternative_approval = True
        _picking, _original, candidate = self._picking()
        pallet = candidate.wms_pallet_id

        def package_version():
            self.env.cr.execute(
                "SELECT ctid::text FROM stock_package WHERE id = %s", [candidate.id]
            )
            return self.env.cr.fetchone()[0]

        before = package_version()
        pallet._wms_set_quarantined()
        self.assertNotEqual(package_version(), before)
        before = package_version()
        pallet.lot_line_ids.write({"expiry_date": date(2027, 5, 2)})
        self.assertNotEqual(package_version(), before)

    def test_canceled_bound_move_cannot_leave_its_transfer(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        move = picking.move_ids
        picking.action_cancel()
        self.assertEqual(move.wms_alternative_plan_snapshot, [[original.id, 30]])
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            move.with_user(self.operator).write({"picking_id": False})
        self.assertEqual(move.picking_id, picking)

    def test_canceled_bound_move_cannot_join_another_transfer(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        move = picking.move_ids
        picking.action_cancel()
        other = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
        })
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            move.with_user(self.operator).write({"picking_id": other.id})
        self.assertEqual(move.picking_id, picking)
        self.assertEqual(move.wms_alternative_plan_snapshot, [[original.id, 30]])

    def test_cancel_cannot_create_a_fresh_move_for_the_same_transfer(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        picking.action_cancel()
        blocker, blocker_original, _ = self._picking()
        self.assertEqual(blocker_original, original)
        values = {
            "picking_id": picking.id,
            "product_id": self.product.id,
            "product_uom_qty": 30,
            "uom_id": self.product.uom_id.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        }
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            self.env["stock.move"].with_user(self.operator).create(values)
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            self.env["stock.move"].with_user(self.operator).with_context(
                default_picking_id=picking.id
            ).create({key: value for key, value in values.items()
                      if key != "picking_id"})
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            picking.with_user(self.operator).write({
                "move_ids": [Command.create({
                    key: value for key, value in values.items()
                    if key != "picking_id"
                })],
            })
        self.assertEqual(picking.move_ids.product_id, self.product)
        self.assertEqual(len(picking.move_ids), 1)

    def test_cancel_cannot_attach_or_delete_moves_to_erase_plan(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, _candidate = self._picking()
        move = picking.move_ids
        picking.action_cancel()
        values = {
            "product_id": self.product.id,
            "product_uom_qty": 30,
            "uom_id": self.product.uom_id.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        }
        replacement = self.env["stock.move"].create(values)
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            replacement.with_user(self.operator).write({"picking_id": picking.id})
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            move.sudo().unlink()
        self.assertEqual(move.wms_alternative_plan_snapshot, [[original.id, 30]])

    def test_transfer_seal_survives_cancel_and_rejects_rpc_reset(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, _original, _candidate = self._picking()
        self.assertTrue(picking.wms_alternative_plan_bound)
        picking.action_cancel()
        with self.assertRaises(AccessError):
            picking.with_user(self.operator).write({
                "wms_alternative_plan_bound": False,
            })
        with self.assertRaises(AccessError):
            picking.with_user(self.operator).write({
                "picking_type_id": self.picking_type_out.copy({
                    "name": "Seal off type 565", "sequence_code": "SEALOFF565",
                    "wms_alternative_approval": False,
                }).id,
            })
        with self.assertRaisesRegex(AccessError, "planned pallet"):
            picking.sudo().unlink()
        self.assertTrue(picking.wms_alternative_plan_bound)

    def test_transfer_seal_cannot_be_supplied_through_create_defaults(self):
        values = {
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
        }
        with self.assertRaises(AccessError):
            self.env["stock.picking"].create({
                **values, "wms_alternative_plan_bound": True,
            })
        picking = self.env["stock.picking"].with_context(
            default_wms_alternative_plan_bound=True
        ).create(values)
        self.assertFalse(picking.wms_alternative_plan_bound)

    def test_approval_does_not_count_with_a_picked_sibling(self):
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        planned = picking.move_line_ids.package_id
        self.assertEqual(len(planned), 2)
        candidate = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-AFTER-PICK-565",
        ).package_id
        candidate.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_alternative_approval = True
        picked_lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == planned[0]
        )
        picked_lines.write({"picked": True})
        self.assertEqual(sum(picked_lines.mapped("qty_picked")), 30)
        self.assertTrue(picking.move_ids.picked)
        screen = self._screen(picking, candidate)
        screen.wms_alternative_original_package_id = planned[1]
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).with_context(
            default_qty_picked=30,
        ).action_approve()
        candidate_lines = picking.move_line_ids.filtered(
            lambda line: line.package_id == candidate
        )
        self.assertTrue(candidate_lines)
        self.assertFalse(any(candidate_lines.mapped("qty_picked")))
        self.assertFalse(any(candidate_lines.mapped("picked")))
        self.assertEqual(sum(picked_lines.mapped("qty_picked")), 30)

    def test_approved_unscanned_pallet_survives_rejected_partial_validation(self):
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        planned = picking.move_line_ids.package_id
        self.assertEqual(len(planned), 2)
        candidate = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-PARTIAL-565",
        ).package_id
        candidate.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_alternative_approval = True
        proposed = self._screen(picking, candidate)
        proposed.wms_alternative_original_package_id = planned[1]
        proposal = self._proposal(proposed)
        proposal.with_user(self.coordinator).action_approve()
        # Counting the *other*, still-planned pallet: a conforming pallet is
        # taken in full at scan time, which clears the wizard, so it must be
        # registered through the detailed package scan and an explicit save.
        action = picking.with_user(self.operator).action_barcode_scan()
        taking = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        taking.product_id = self.product
        taking.location_id = planned[0].quant_ids.location_id
        taking.barcode = planned[0].name
        self.assertTrue(taking.process_barcode_package_id(), taking.message)
        self.assertEqual(taking.package_id, planned[0])
        taking.product_qty = 30
        self.assertTrue(taking.action_confirm(), taking.message)
        move = picking.move_ids
        before_plan = move.wms_alternative_plan_snapshot
        before_lines = [(line.id, line.package_id.id, line.quantity,
                         line.qty_picked, line.picked, line.barcode_scanned)
                        for line in picking.move_line_ids.sorted("id")]
        before_stock = [(quant.id, quant.quantity, quant.reserved_quantity)
                        for quant in candidate.quant_ids.sorted("id")]
        for validate in (picking.button_validate, picking._action_done, move._action_done):
            with self.subTest(validate=validate), self.assertRaisesRegex(
                UserError, "Scan the approved pallet"
            ):
                validate()
            self.assertNotEqual(picking.state, "done")
            self.assertFalse(picking.backorder_ids)
            self.assertEqual(proposal.state, "approved")
            self.assertEqual(move.wms_alternative_plan_snapshot, before_plan)
            self.assertEqual(
                [(line.id, line.package_id.id, line.quantity,
                  line.qty_picked, line.picked, line.barcode_scanned)
                 for line in picking.move_line_ids.sorted("id")],
                before_lines,
            )
            self.assertEqual(
                [(quant.id, quant.quantity, quant.reserved_quantity)
                 for quant in candidate.quant_ids.sorted("id")],
                before_stock,
            )

    def test_one_of_two_whole_reserved_pallets_can_be_replaced(self):
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": self.product.id,
                "product_uom_qty": 60,
                "uom_id": self.product.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        originals = picking.move_line_ids.package_id
        self.assertEqual(len(originals), 2)
        third = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-C-565",
        )
        third.package_id.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, third.package_id)
        with self.assertRaises(UserError):
            screen.action_wms_propose_alternative()
        selected = originals[0]
        screen.wms_alternative_original_package_id = selected
        proposal = self._proposal(screen)
        self.assertEqual(proposal.original_package_id, selected)
        self.assertEqual(proposal.quantity, 30)
        proposal.with_user(self.coordinator).action_approve()
        self.assertEqual(
            picking.move_line_ids.package_id,
            (originals - selected) | third.package_id,
        )
        self.assertFalse(any(picking.move_line_ids.mapped("qty_picked")))
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        taken = picking.move_line_ids.filtered(
            lambda line: line.package_id == third.package_id
        )
        self.assertEqual(sum(taken.mapped("qty_picked")), 30)
        self.assertEqual(taken.wms_swap_replaced_package_id, selected)

    def test_client_expiry_requires_recorded_candidate_expiry(self):
        undated = self._make_pallet(
            self.product, 30, owner=self.alpha, name="ALT-NO-DLC-565"
        )
        undated.package_id.quant_ids.owner_id = self.alpha
        request = self._make_request(strategy="fifo")
        self._import(request, [list(HEADER), [
            "REF-DLC-565", self.product.default_code, "Article", 30,
            "carton", "", "", date(2027, 5, 1),
        ]])
        picking = request.action_generate_picking()
        self.assertEqual(request.line_ids.expiry_date, date(2027, 5, 1))
        self.picking_type_out.wms_alternative_approval = True
        with self.assertRaises(UserError):
            self._proposal(self._screen(picking, undated.package_id))
        self.assertFalse(picking.move_line_ids.qty_picked)

    def test_competing_proposals_one_approval_supersedes_other(self):
        picking, original, proposed = self._picking()
        third = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-C",
        )
        third.package_id.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_alternative_approval = True
        first = self._proposal(self._screen(picking, proposed))
        second = self._proposal(self._screen(picking, third.package_id))
        first.with_user(self.coordinator).action_approve()
        self.assertEqual(second.state, "superseded")
        with self.assertRaises(UserError):
            second.with_user(self.coordinator).action_approve()
        self.assertEqual(picking.move_line_ids.package_id, proposed)
        self.assertNotEqual(picking.move_line_ids.package_id, original)

    def test_second_replacement_supersedes_first_approval(self):
        """A->B then B->C, before any count: approving the second replacement
        retires the first approval, so the finish guard waits only for C, the
        still-reserved (active) approved pallet, and departure is not blocked
        by the obsolete B. Superseding must preserve the FIRST coordinator's
        decision (decider and timestamp): the audit trail is immutable."""
        self.picking_type_out.wms_alternative_approval = True
        picking, _original_a, proposed_b = self._picking()
        candidate_c = self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-SECOND-C",
        ).package_id
        candidate_c.quant_ids.owner_id = self.alpha
        # X approves A->B; Y (a different coordinator) later approves B->C.
        coordinator_x = self.coordinator
        coordinator_y = coordinator_x.copy({
            "name": "Alternative coordinator Y",
            "login": "alternative.coordinator.y",
        })
        first_screen = self._screen(picking, proposed_b)
        first = self._proposal(first_screen)
        first.with_user(coordinator_x).action_approve()
        self.assertEqual(first.state, "approved")
        self.assertEqual(picking.move_line_ids.package_id, proposed_b)
        first_decider = first.decided_by_id
        first_decided_datetime = first.decided_datetime
        self.assertEqual(first_decider, coordinator_x)
        self.assertTrue(first_decided_datetime)
        # Replace B (now the reserved pallet) with C before counting anything.
        second_screen = self._screen(picking, candidate_c)
        second = self._proposal(second_screen)
        self.assertEqual(second.original_package_id, proposed_b)
        second.with_user(coordinator_y).action_approve()
        self.assertEqual(second.state, "approved")
        self.assertEqual(first.state, "superseded")
        # The first decision is history, not the second approver's decision.
        self.assertEqual(first.decided_by_id, first_decider)
        self.assertEqual(first.decided_by_id, coordinator_x)
        self.assertNotEqual(first.decided_by_id, coordinator_y)
        self.assertEqual(first.decided_datetime, first_decided_datetime)
        self.assertEqual(picking.move_line_ids.package_id, candidate_c)
        # Count C in full, then validate: only the active approval (C) matters.
        second_screen.product_qty = 30
        self.assertTrue(second_screen.action_confirm(), second_screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")

    def test_return_to_first_pallet_does_not_change_decided_proof(self):
        self.picking_type_out.wms_alternative_approval = True
        picking, original, alternative = self._picking()
        first = self._proposal(self._screen(picking, alternative))
        first.with_user(self.coordinator).action_approve()
        self.assertEqual(picking.move_line_ids.package_id, alternative)
        screen = self._screen(picking, original)
        second = self._proposal(screen)
        second.with_user(self.coordinator).action_approve()
        self.assertEqual(first.state, "superseded")
        self.assertFalse(first.original_count_started)
        self.assertEqual(picking.move_line_ids.package_id, original)
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")

    def test_foreign_owner_cannot_be_proposed(self):
        picking, original, _proposed = self._picking()
        foreign = self._make_pallet(
            self.product, 30, owner=self.gamma, expiry_date=date(2027, 5, 1),
            name="ALT-FOREIGN",
        )
        foreign.package_id.quant_ids.owner_id = self.gamma
        self.picking_type_out.wms_alternative_approval = True
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen._barcode_scanned = foreign.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertFalse(screen.action_confirm())
        with self.assertRaises(UserError):
            screen.action_wms_propose_alternative()
        self.assertEqual(picking.move_line_ids.package_id, original)
        self.assertFalse(self.env["wms.alternative.pallet.proposal"].search([
            ("picking_id", "=", picking.id),
        ]))

    def test_approved_candidate_changed_before_scan_is_not_counted(self):
        picking, _original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        screen = self._screen(picking, proposed)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        proposed.wms_pallet_id.lot_line_ids.expiry_date = date(2027, 6, 1)
        screen.product_qty = 30
        with self.assertRaisesRegex(UserError, "reservation has changed"):
            screen.action_confirm()
        self.assertFalse(picking.move_line_ids.qty_picked)

    def test_decision_outside_company_is_refused(self):
        picking, _original, proposed = self._picking()
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(self._screen(picking, proposed))
        other_company = self.env["res.company"].create({"name": "Other 3PL 565"})
        with self.assertRaises(AccessError):
            proposal.with_user(self.coordinator).with_context(
                allowed_company_ids=[other_company.id]
            ).action_approve()
        self.assertEqual(proposal.state, "pending")

    def test_proposal_controls_render_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_scan_enforce"], ["fr_FR"], overwrite=True
        )
        view = self.env.ref(
            "wms_scan_enforce.wms_view_stock_barcodes_read_picking_form_pallet_swap"
        )
        arch = view.with_context(lang="fr_FR").arch_db
        self.assertIn("Palette alternative : autorisation", arch)
        self.assertIn("Proposer une autre palette", arch)
        self.assertNotIn("Alternative pallet: coordinator", arch)

    def test_policy_off_keeps_immediate_swap(self):
        picking, original, proposed = self._picking()
        screen = self._screen(picking, proposed)
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            picking.move_line_ids.filtered(lambda line: line.package_id == proposed)
            .wms_swap_replaced_package_id, original,
        )

    def test_sealed_return_proof_survives_company_3pl_disable(self):
        self.picking_type_out.wms_alternative_approval = True
        unproved, _original, candidate = self._picking()
        self._proposal(self._screen(unproved, candidate), declare=False)
        self.assertTrue(unproved.wms_alternative_plan_bound)
        self.env.company.wms_3pl = False
        with self.assertRaisesRegex(UserError, "Declare whether the original"):
            unproved._wms_check_alternative_return_proof()

        self.env.company.wms_3pl = True
        fresh = [
            self._make_pallet(
                self.product, 30, owner=self.alpha,
                expiry_date=date(2027, 5, 1), name=name,
            )
            for name in ("ALT-C", "ALT-D")
        ]
        for pallet in fresh:
            pallet.package_id.quant_ids.owner_id = self.alpha
        picking, _original, candidate = self._picking(pallets=fresh)
        screen = self._screen(picking, candidate)
        proposal = self._proposal(screen)
        proposal.with_user(self.coordinator).action_approve()
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        self.env.company.wms_3pl = False
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertTrue(picking.wms_alternative_return_proof_snapshot)
        content = self._render_final_delivery_note(picking)
        self.assertIn(b"Original pallet return", content)
        self.assertIn(b"Never moved", content)

    def test_never_armed_non_3pl_delivery_needs_no_return_proof(self):
        self.picking_type_out.wms_alternative_approval = True
        self.env.company.wms_3pl = False
        picking, original, _candidate = self._picking()
        self.assertFalse(picking.wms_alternative_plan_bound)
        self.assertFalse(any(picking.move_ids.mapped("wms_alternative_plan_snapshot")))
        action = picking.with_user(self.operator).action_barcode_scan()
        screen = self.env["wiz.stock.barcodes.read.picking"].with_user(
            self.operator
        ).browse(action["res_id"])
        screen.product_id = self.product
        screen.location_id = original.quant_ids.location_id
        screen.barcode = original.name
        self.assertTrue(screen.process_barcode_package_id())
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertNotIn(
            b"Original pallet return", self._render_final_delivery_note(picking)
        )

    def test_proved_split_cancellation_releases_remainder_snapshot(self):
        item = self._make_product("Split release cartons", "ALT-SPLIT-RELEASE")
        original_pallet = self._make_pallet(
            item, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-SPLIT-ORIGIN",
        )
        original_pallet.package_id.quant_ids.owner_id = self.alpha
        original = original_pallet.package_id
        self.picking_type_out.reservation_method = "manual"
        self.picking_type_out.reservation_days_before = 0
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.picking_type_out.id,
            "scheduled_date": fields.Datetime.now() + timedelta(days=30),
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": item.id,
                "product_uom_qty": 40,
                "uom_id": item.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
            })],
        })
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        candidate = self._make_pallet(
            item, 30, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="ALT-SPLIT-CANDIDATE",
        )
        candidate.package_id.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_alternative_approval = True
        proposal = self._proposal(
            self._screen(picking, candidate.package_id), declare=False
        )
        proposal.original_location_id.barcode = "SPLIT-RELEASE-SLOT"
        wizard = self._return_wizard(proposal)
        wizard.action_declare_needs_return()
        wizard.write({
            "pallet_barcode": original.name,
            "location_barcode": proposal.original_location_id.barcode,
        })
        wizard.action_confirm_return()
        self.assertTrue(proposal.return_proved_datetime)

        picking.action_split_transfer()
        remainder = picking.backorder_ids
        self.assertEqual(len(remainder), 1)
        self.assertEqual(remainder.move_ids.product_uom_qty, 10)
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 30)
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))
        self.assertTrue(proposal.original_reservation_released)

        remainder.move_ids.with_context(
            **{RESERVE_PACKAGE_KEY: original.id}
        )._action_assign()
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 10)
        other_type = self.picking_type_out.copy({
            "name": "Other split release shipment",
            "sequence_code": "ALT-SPLIT-OTHER",
            "wms_alternative_approval": False,
            "wms_scan_required": False,
            "create_backorder": "never",
        })
        other = self.env["stock.picking"].create({
            "picking_type_id": other_type.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customer_loc.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [Command.create({
                "product_id": item.id,
                "product_uom_qty": 20,
                "uom_id": item.uom_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "wms_restrict_pallet_id": original_pallet.id,
            })],
        })
        other.action_confirm()
        other.action_assign()
        self.assertEqual(sum(other.move_line_ids.mapped("quantity_product_uom")), 20)
        other.move_line_ids.picked = True
        other.button_validate()
        self.assertEqual(other.state, "done")
        self.assertEqual(sum(original.quant_ids.mapped("reserved_quantity")), 10)

        remainder.action_cancel()
        self.assertEqual(remainder.state, "cancel")
        self.assertTrue(proposal.return_proved_datetime)
        self.assertFalse(sum(original.quant_ids.mapped("reserved_quantity")))
