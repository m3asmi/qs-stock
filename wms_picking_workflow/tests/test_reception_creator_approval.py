# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""A reception's creator cannot approve its own validation tiers."""

from lxml import etree

from odoo import SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command
from odoo.tests import tagged

from .test_n3_in_place import ValidationCase


@tagged("post_install", "-at_install")
class TestReceptionCreatorApproval(ValidationCase):
    def _reception_created_by(self, creator):
        source = self.env.ref("stock.stock_location_suppliers")
        destination = self.warehouse.lot_stock_id
        picking = self.env["stock.picking"].with_user(creator).create(
            {
                "picking_type_id": self.warehouse.in_type_id.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "wms_valeur_declaree": 1000.0,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": source.id,
                            "location_dest_id": destination.id,
                        }
                    )
                ],
            }
        )
        self.assertEqual(picking.create_uid, creator)
        picking.request_validation()
        self.assertEqual(len(picking.review_ids), 2)
        return picking

    def test_creator_cannot_approve_ordinary_tier_and_peer_can(self):
        creator = self.users["reception"]
        picking = self._reception_created_by(creator)
        first = self._review(picking, "tier_def_incoming_n2")
        self.assertTrue(picking.with_user(creator).can_review)
        self.assertFalse(picking.with_user(creator).wms_reception_approval_allowed)
        with self.assertRaises(UserError):
            picking.with_user(creator).validate_tier()
        with self.assertRaises(UserError):
            picking.with_user(creator)._validate_tier(first)
        self.assertNotEqual(first.status, "approved")

        peer = self.env["res.users"].create(
            {
                "name": "Peer reception approver",
                "login": "peer_reception_approver",
                "group_ids": [
                    Command.set(
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_picking_workflow.group_n2_chef_entrepot"
                            ).id,
                        ]
                    )
                ],
            }
        )
        self.assertTrue(picking.with_user(peer).can_review)
        picking.with_user(peer).validate_tier()
        self.assertEqual(first.status, "approved")
        self.assertEqual(first.done_by, peer)

    def test_creator_cannot_approve_final_or_in_place_tiers(self):
        creator = self.users["final"]
        picking = self._reception_created_by(creator)
        self.assertTrue(picking.with_user(creator).can_review)
        with self.assertRaises(UserError):
            picking.with_user(creator).validate_tier()
        with self.assertRaises(UserError):
            picking.with_user(creator)._validate_tier(picking.review_ids)
        self.assertFalse(picking.review_ids.filtered(lambda review: review.status == "approved"))

        alternate = self.env["res.users"].create(
            {
                "name": "Alternate final approver",
                "login": "alternate_final_approver",
                "group_ids": [
                    Command.set(
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_picking_workflow.group_n3_resp_logistique"
                            ).id,
                        ]
                    )
                ],
            }
        )
        picking.with_user(alternate).validate_tier()
        self.assertEqual(set(picking.review_ids.mapped("status")), {"approved"})
        self.assertEqual(picking.review_ids.done_by, alternate)

    def test_creator_admin_and_comment_wizard_cannot_approve(self):
        creator = self.env["res.users"].create(
            {
                "name": "Reception administrator creator",
                "login": "reception_administrator_creator",
                "group_ids": [
                    Command.set(
                        [
                            self.env.ref("stock.group_stock_user").id,
                            self.env.ref(
                                "wms_picking_workflow.group_reception_admin"
                            ).id,
                        ]
                    )
                ],
            }
        )
        picking = self._reception_created_by(creator)
        self.env.ref("wms_picking_workflow.tier_def_incoming_n3").has_comment = True
        with self.assertRaises(UserError):
            picking.with_user(creator).validate_tier()
        wizard = self.env["comment.wizard"].with_user(creator).create(
            {
                "res_model": "stock.picking",
                "res_id": picking.id,
                "review_ids": [Command.set(picking.review_ids.ids)],
                "validate_reject": "validate",
                "comment": "Attempted self approval",
            }
        )
        with self.assertRaises(UserError):
            wizard.add_comment()
        self.assertFalse(picking.review_ids.filtered(lambda review: review.status == "approved"))

    def test_base_administrator_can_approve_own_reception(self):
        administrator = self.env.ref("base.user_admin")
        administrator.write(
            {
                "group_ids": [
                    Command.link(
                        self.env.ref(
                            "wms_picking_workflow.group_reception_admin"
                        ).id
                    )
                ]
            }
        )
        picking = self._reception_created_by(administrator)
        self.assertTrue(picking.with_user(administrator).can_review)
        self.assertTrue(picking.with_user(administrator).wms_reception_approval_allowed)
        picking.with_user(administrator).validate_tier()
        self.assertEqual(set(picking.review_ids.mapped("status")), {"approved"})
        self.assertEqual(picking.review_ids.done_by, administrator)

    def test_reception_approval_button_names_its_action(self):
        arch = etree.fromstring(
            self.env["stock.picking"].get_view(view_type="form")["arch"]
        )
        buttons = arch.xpath("//button[@name='validate_tier']")
        self.assertEqual(len(buttons), 2)
        reception_button = next(
            button for button in buttons if button.get("string") == "Approuver la réception"
        )
        self.assertIn(
            "picking_type_code != 'incoming'", reception_button.get("invisible")
        )

    def test_creator_cannot_approve_by_direct_review_write(self):
        creator = self.users["reception"]
        picking = self._reception_created_by(creator)
        first = self._review(picking, "tier_def_incoming_n2")
        with self.assertRaises(UserError):
            first.with_user(creator).write(
                {"status": "approved", "done_by": creator.id}
            )
        with self.assertRaises(UserError):
            self.env["tier.review"].with_user(creator).with_context(
                default_model="stock.picking",
                default_res_id=picking.id,
                default_status="approved",
            ).create({"definition_id": first.definition_id.id})
        self.assertNotEqual(first.status, "approved")

    def test_creator_can_still_reject_with_a_reason(self):
        creator = self.users["reception"]
        picking = self._reception_created_by(creator)
        action = picking.with_user(creator).reject_tier()
        wizard = self.env["comment.wizard"].with_user(creator).create(
            {
                "res_model": "stock.picking",
                "res_id": picking.id,
                "review_ids": [Command.set(action["context"]["default_review_ids"])],
                "validate_reject": "reject",
                "comment": "Pallets require another control",
            }
        )
        wizard.add_comment()
        first = self._review(picking, "tier_def_incoming_n2")
        self.assertEqual(first.status, "rejected")
        self.assertEqual(first.comment, "Pallets require another control")

    def test_sudo_does_not_let_a_normal_creator_approve(self):
        creator = self.users["final"]
        picking = self._reception_created_by(creator)
        with self.assertRaises(UserError):
            picking.sudo().validate_tier()
        with self.assertRaises(UserError):
            picking.sudo()._validate_tier(picking.review_ids)
        with self.assertRaises(UserError):
            self._review(picking, "tier_def_incoming_n3").with_user(creator).sudo().write(
                {"status": "approved", "done_by": creator.id}
            )
        self.assertFalse(picking.review_ids.filtered(lambda review: review.status == "approved"))

    def test_actual_superuser_creator_and_outgoing_still_approve(self):
        superuser = self.env["res.users"].browse(SUPERUSER_ID)
        picking = self._reception_created_by(superuser)
        # user_root is archived and cannot be an OCA button reviewer.
        # The explicit superuser exception applies to the ORM decision.
        picking.review_ids.with_user(superuser).write(
            {"status": "approved", "done_by": superuser.id}
        )
        self.assertEqual(set(picking.review_ids.mapped("status")), {"approved"})
        self.assertEqual(picking.review_ids.done_by, superuser)

        outgoing = self._expedition()
        outgoing.with_user(self.users["shipment"]).validate_tier()
        self.assertEqual(set(outgoing.review_ids.mapped("status")), {"approved"})

    def test_locked_reception_cannot_become_another_operation(self):
        receipt = self._reception()
        self.assertTrue(receipt.wms_n3_verrouille)
        reviews = receipt.review_ids
        receipt.with_user(self.users["reception"]).validate_tier()
        self.assertTrue(
            reviews.filtered(lambda review: review.status == "approved")
        )
        statuses = reviews.mapped("status")
        with self.assertRaisesRegex(UserError, "Final reception validation"):
            receipt.with_user(self.users["reception"]).write(
                {"picking_type_id": self.warehouse.out_type_id.id}
            )
        self.assertEqual(receipt.picking_type_id, self.warehouse.in_type_id)
        self.assertEqual(receipt.review_ids, reviews)
        self.assertEqual(reviews.mapped("status"), statuses)

    def test_operation_type_transition_recomposes_reception_reviews(self):
        changer = self.env["res.users"].create(
            {
                "name": "Stock manager changing operation type",
                "login": "reception_type_stock_manager",
                "group_ids": [
                    Command.set([self.env.ref("stock.group_stock_manager").id])
                ],
            }
        )
        outgoing = self._expedition()
        self.assertNotEqual(outgoing.create_uid, changer)
        old_outgoing_reviews = outgoing.review_ids
        outgoing.with_user(self.users["shipment"]).validate_tier()
        self.assertEqual(old_outgoing_reviews.status, "approved")
        outgoing.with_user(changer).write(
            {"picking_type_id": self.warehouse.in_type_id.id}
        )
        self.assertFalse(old_outgoing_reviews.exists())
        self.assertFalse(outgoing.review_ids)
        outgoing.request_validation()
        self.assertEqual(len(outgoing.review_ids), 2)

    def test_locked_reception_keeps_n3_on_another_reception_type(self):
        alternate = self.warehouse.in_type_id.copy(
            {"name": "Alternate 3PL reception", "sequence_code": "INB4"}
        )
        receipt = self._reception()
        reviews = receipt.review_ids
        self.assertTrue(receipt.wms_n3_verrouille)
        receipt.with_user(self.users["reception"]).write(
            {"picking_type_id": alternate.id}
        )
        self.assertFalse(reviews.exists())
        self.assertTrue(receipt.wms_n3_verrouille)
        receipt.request_validation()
        self.assertEqual(len(receipt.review_ids), 2)

    def test_noop_and_unrelated_type_changes_keep_reviews(self):
        receipt = self._reception()
        reviews = receipt.review_ids
        with self.assertRaises(ValidationError):
            receipt.write({"picking_type_id": receipt.picking_type_id.id})
        self.assertEqual(receipt.review_ids, reviews)

        outgoing = self._expedition()
        reviews = outgoing.review_ids
        with self.assertRaises(ValidationError):
            outgoing.write({"picking_type_id": self.warehouse.int_type_id.id})
        self.assertEqual(outgoing.review_ids, reviews)

    def test_type_transition_keeps_picking_write_acl(self):
        user = self.env["res.users"].create(
            {
                "name": "Reception reader without stock rights",
                "login": "reception_type_reader",
                "group_ids": [Command.set([self.env.ref("base.group_user").id])],
            }
        )
        receipt = self._reception()
        reviews = receipt.review_ids
        with self.assertRaises(AccessError):
            receipt.with_user(user).write(
                {"picking_type_id": self.warehouse.out_type_id.id}
            )
        self.assertEqual(receipt.review_ids, reviews)
