# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La validation finale approuve à la place de la validation de la réception
(décisions de l'exploitant du 2026-09-23 et du 2026-10-15).

Écart assumé à la règle N3 : le titulaire de la validation finale peut valider
seul une réception. Le palier qu'il remplace le dit. La validation de la
réception garde l'ordre strict, et personne ne remplace la validation finale.
Depuis le 2026-10-15, une approbation par flux : l'expédition n'a que sa
validation, qu'aucun groupe de réception ne donne.
"""

from lxml import etree

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase

from .test_wms_picking_workflow import _wms_category_vals


class PickingCase(TransactionCase):
    """Une réception à deux étapes et une expédition à une."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.write({"wms_n3_mode": "toujours", "wms_seuil_n3": 0.0})
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article N3 à la place",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

    def _picking(self, picking_type, source, destination):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "wms_valeur_declaree": 1000.0,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": source.id,
                            "location_dest_id": destination.id,
                        },
                    )
                ],
            }
        )
        picking.request_validation()
        return picking

    def _reception(self):
        return self._picking(
            self.warehouse.in_type_id,
            self.env.ref("stock.stock_location_suppliers"),
            self.warehouse.lot_stock_id,
        )

    def _expedition(self):
        return self._picking(
            self.warehouse.out_type_id,
            self.warehouse.lot_stock_id,
            self.env.ref("stock.stock_location_customers"),
        )

    def _review(self, picking, definition):
        """La revue du palier ``definition`` (identifiant XML sans module)."""
        return picking.review_ids.filtered(
            lambda review: review.definition_id
            == self.env.ref("wms_picking_workflow.%s" % definition)
        )


class ValidationCase(PickingCase):
    """Un titulaire par groupe de validation : ``reception`` et ``final`` en
    réception, ``shipment`` en sortie."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users = {
            level: cls.env["res.users"].create(
                {
                    "name": "Place %s" % level,
                    "login": "n3_place_%s" % level,
                    "group_ids": [
                        (
                            6,
                            0,
                            [
                                cls.env.ref("stock.group_stock_user").id,
                                cls.env.ref("wms_picking_workflow.%s" % group).id,
                            ],
                        )
                    ],
                }
            )
            for level, group in (
                ("reception", "group_n2_chef_entrepot"),
                ("final", "group_n3_resp_logistique"),
                ("shipment", "group_shipping_second_check"),
            )
        }

    def _can(self, picking, level):
        picking.invalidate_recordset(["can_review"])
        return picking.with_user(self.users[level]).can_review


class TestN3InPlace(ValidationCase):
    def test_final_validation_alone_approves_a_reception(self):
        picking = self._reception()
        self.assertEqual(len(picking.review_ids), 2)
        self.assertTrue(
            self._can(picking, "final"), "la validation finale agit sans attendre"
        )
        picking.with_user(self.users["final"]).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])
        self.assertEqual(picking.validation_status, "validated")
        self.assertEqual(set(picking.review_ids.mapped("status")), {"approved"})
        self.assertEqual(picking.review_ids.done_by, self.users["final"])

    def test_in_place_approval_is_traced(self):
        picking = self._reception()
        picking.with_user(self.users["final"]).validate_tier()
        in_place = self._review(picking, "tier_def_incoming_n2")
        self.assertEqual(in_place.done_by, self.users["final"])
        self.assertIn("à la place de", in_place.comment)
        own = self._review(picking, "tier_def_incoming_n3")
        self.assertFalse(own.comment, "son propre palier n'est pas « à la place »")
        self.assertTrue(
            picking.message_ids.filtered(lambda m: "à la place de" in (m.body or "")),
            "le fil de discussion garde la décision",
        )

    def test_final_after_the_reception_validation_approves_only_its_own(self):
        picking = self._reception()
        picking.with_user(self.users["reception"]).validate_tier()
        picking.with_user(self.users["final"]).validate_tier()
        first = self._review(picking, "tier_def_incoming_n2")
        self.assertEqual(first.done_by, self.users["reception"])
        self.assertFalse(first.comment)
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")

    def test_reception_validation_does_not_replace_the_final(self):
        picking = self._reception()
        picking.with_user(self.users["reception"]).validate_tier()
        self.assertFalse(self._can(picking, "reception"), "son palier est fait")
        picking.with_user(self.users["reception"]).validate_tier()
        final = self._review(picking, "tier_def_incoming_n3")
        self.assertNotEqual(final.status, "approved")
        picking.invalidate_recordset(["validation_status"])
        self.assertNotEqual(picking.validation_status, "validated")

    def test_a_shipment_is_validated_after_one_approval(self):
        picking = self._expedition()
        self.assertEqual(len(picking.review_ids), 1)
        self.assertTrue(self._can(picking, "shipment"))
        picking.with_user(self.users["shipment"]).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")
        review = self._review(picking, "tier_def_outgoing_n2")
        self.assertEqual(review.done_by, self.users["shipment"])
        self.assertFalse(review.comment, "personne n'est remplacé")

    def test_shipment_administrator_approves_as_itself(self):
        admin = self.env["res.users"].create({
            "name": "Shipment administrator",
            "login": "shipment_administrator_tier",
            "group_ids": [(6, 0, [
                self.env.ref("wms_security.group_shipment_administrator").id,
                self.env.ref("stock.group_stock_user").id,
            ])],
        })
        picking = self._expedition()
        self.assertTrue(picking.with_user(admin).can_review)
        picking.with_user(admin).validate_tier()
        review = self._review(picking, "tier_def_outgoing_n2")
        self.assertEqual(review.done_by, admin)
        self.assertEqual(review.status, "approved")

    def test_shipment_administrator_needs_write_access_to_approve_or_reject(self):
        admin = self.env["res.users"].create({
            "name": "Shipment approval without stock access",
            "login": "shipment_admin_without_stock_access",
            "group_ids": [(6, 0, [
                self.env.ref("base.group_user").id,
                self.env.ref("wms_security.group_shipment_administrator").id,
            ])],
        })
        self.assertFalse(admin.has_group("stock.group_stock_user"))
        for action in ("validate_tier", "reject_tier"):
            picking = self._expedition()
            with self.subTest(action=action), self.assertRaises(AccessError):
                getattr(picking.with_user(admin), action)()
            self.assertNotIn("approved", picking.review_ids.mapped("status"))
            self.assertNotIn("rejected", picking.review_ids.mapped("status"))
        picking = self._expedition()
        wizard = self.env["comment.wizard"].with_user(admin).create({
            "res_model": "stock.picking",
            "res_id": picking.id,
            "review_ids": [(6, 0, picking.review_ids.ids)],
            "validate_reject": "validate",
            "comment": "should not persist",
        })
        with self.assertRaises(AccessError):
            wizard.add_comment()
        self.assertFalse(picking.review_ids.comment)

    def test_approval_refuses_reviews_from_another_picking_even_on_reception(self):
        admin = self.env["res.users"].create({
            "name": "Shipment approval with stock access",
            "login": "shipment_admin_review_scope",
            "group_ids": [(6, 0, [
                self.env.ref("wms_security.group_shipment_administrator").id,
                self.env.ref("stock.group_stock_user").id,
            ])],
        })
        other = self._expedition()
        for picking in (self._expedition(), self._reception()):
            for action in ("_validate_tier", "_rejected_tier"):
                with self.subTest(picking=picking.name, action=action), self.assertRaises(
                    AccessError
                ):
                    getattr(picking.with_user(admin), action)(other.review_ids)
        self.assertNotIn("approved", other.review_ids.mapped("status"))
        self.assertNotIn("rejected", other.review_ids.mapped("status"))

    def test_comment_wizard_checks_review_scope_even_on_reception(self):
        admin = self.env["res.users"].create({
            "name": "Shipment wizard approver",
            "login": "shipment_admin_wizard_scope",
            "group_ids": [(6, 0, [
                self.env.ref("wms_security.group_shipment_administrator").id,
                self.env.ref("stock.group_stock_user").id,
            ])],
        })
        other = self._expedition()
        for picking in (self._expedition(), self._reception()):
            wizard = self.env["comment.wizard"].with_user(admin).create({
                "res_model": "stock.picking",
                "res_id": picking.id,
                "review_ids": [(6, 0, other.review_ids.ids)],
                "validate_reject": "validate",
                "comment": "wrong transfer",
            })
            with self.subTest(picking=picking.name), self.assertRaises(AccessError):
                wizard.add_comment()
            self.assertFalse(other.review_ids.comment)

    def test_picking_form_shows_the_n3_rule(self):
        arch = etree.fromstring(
            self.env["stock.picking"].get_view(view_type="form")["arch"]
        )
        for field in ("wms_n3_requis", "wms_n3_verrouille", "wms_n3_valeur_retenue"):
            self.assertTrue(arch.xpath("//field[@name='%s']" % field), field)
