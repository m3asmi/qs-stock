# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .test_n3_in_place import ValidationCase


@tagged("post_install", "-at_install")
class TestRejectionReason(ValidationCase):
    def _decision(self, picking, level, reason):
        user = self.users[level]
        action = picking.with_user(user).reject_tier()
        self.assertEqual(action["res_model"], "comment.wizard")
        wizard = self.env["comment.wizard"].with_user(user).create(
            {
                "res_model": "stock.picking",
                "res_id": picking.id,
                "review_ids": [Command.set(action["context"]["default_review_ids"])],
                "validate_reject": "reject",
                "comment": reason,
            }
        )
        return wizard

    def test_reception_rejection_requires_a_new_reason_and_records_it(self):
        picking = self._reception()
        review = self._review(picking, "tier_def_incoming_n2")
        with self.assertRaises(UserError):
            picking.with_user(self.users["reception"])._rejected_tier(review)
        self.assertEqual(review.status, "pending")
        wizard = self._decision(picking, "reception", "  ")
        with self.assertRaises(UserError):
            wizard.add_comment()
        self.assertFalse(review.comment)
        wizard.comment = "Damaged pallets"
        wizard.add_comment()
        self.assertEqual(review.status, "rejected")
        self.assertEqual(review.comment, "Damaged pallets")
        self.assertTrue(
            picking.message_ids.filtered(lambda m: "Damaged pallets" in (m.body or ""))
        )

    def test_shipment_rejection_requires_reason_and_records_it(self):
        picking = self._expedition()
        review = self._review(picking, "tier_def_outgoing_n2")
        with self.assertRaises(UserError):
            picking.with_user(self.users["shipment"])._rejected_tier(review)
        self.assertEqual(review.status, "pending")
        self._decision(picking, "shipment", "Wrong customer label").add_comment()
        self.assertEqual(review.status, "rejected")
        self.assertEqual(review.comment, "Wrong customer label")
        self.assertTrue(
            picking.message_ids.filtered(
                lambda m: "Wrong customer label" in (m.body or "")
            )
        )

    def test_rejection_notification_uses_the_fresh_reason(self):
        definition = self.env.ref("wms_picking_workflow.tier_def_outgoing_n2")
        definition.write({"approve_sequence": False, "notify_on_rejected": True})
        picking = self._expedition()
        review = self._review(picking, "tier_def_outgoing_n2")
        review.comment = "Previous note"
        self._decision(picking, "shipment", "Current refusal reason").add_comment()

        subtype = self.env.ref("base_tier_validation.mt_tier_validation_rejected")
        notices = picking.message_ids.filtered(lambda message: message.subtype_id == subtype)
        self.assertTrue(notices)
        self.assertIn("Current refusal reason", notices[0].body)
        self.assertNotIn("Previous note", notices[0].body)

    def test_review_write_cannot_reject_without_the_picking_decision(self):
        for maker, level, definition in (
            (self._reception, "reception", "tier_def_incoming_n2"),
            (self._expedition, "shipment", "tier_def_outgoing_n2"),
        ):
            with self.subTest(level=level):
                picking = maker()
                review = self._review(picking, definition).with_user(self.users[level])
                messages = picking.message_ids
                with self.assertRaises(UserError):
                    review.write({"status": "rejected"})
                with self.assertRaises(UserError):
                    review.with_context(
                        _wms_picking_rejection_capability=True
                    ).write({"status": "rejected"})
                self.assertNotEqual(review.status, "rejected")
                self.assertFalse(review.comment)
                self.assertEqual(picking.message_ids, messages)

    def test_review_create_cannot_start_rejected_even_from_context_default(self):
        picking = self._reception()
        review = self._review(picking, "tier_def_incoming_n2")
        model = self.env["tier.review"].with_user(self.users["reception"])
        vals = {
            "model": "stock.picking",
            "res_id": picking.id,
            "definition_id": review.definition_id.id,
        }
        count = model.search_count([("model", "=", "stock.picking"), ("res_id", "=", picking.id)])
        with self.assertRaises(UserError):
            model.create({**vals, "status": "rejected"})
        with self.assertRaises(UserError):
            model.with_context(default_status="rejected").create(vals)
        self.assertEqual(
            model.search_count([("model", "=", "stock.picking"), ("res_id", "=", picking.id)]),
            count,
        )

    def test_approval_does_not_ask_for_a_comment(self):
        for maker, level in (
            (self._reception, "reception"),
            (self._expedition, "shipment"),
        ):
            with self.subTest(level=level):
                picking = maker()
                self.assertFalse(picking.with_user(self.users[level]).validate_tier())
                self.assertTrue(
                    picking.review_ids.filtered(
                        lambda r: r.done_by == self.users[level]
                        and r.status == "approved"
                        and not r.comment
                    )
                )
