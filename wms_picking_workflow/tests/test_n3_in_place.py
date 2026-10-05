# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Le N3 approuve à la place de N1 et N2 (décision de l'exploitant, 2026-09-23).

Écart assumé à la règle N3 : le responsable logistique peut valider seul un
transfert, réception ou expédition. Chaque palier qu'il remplace le dit.
Depuis le 2026-10-03 (logique Odoo), le N2 approuve aussi à la place du N1 ; le
N1 garde l'ordre strict, et personne ne remplace le N3.
"""

from lxml import etree

from odoo.tests.common import TransactionCase

from .test_wms_picking_workflow import _wms_category_vals


class TestN3InPlace(TransactionCase):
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
                ("n1", "group_n1_magasinier"),
                ("n2", "group_n2_chef_entrepot"),
                ("n3", "group_n3_resp_logistique"),
            )
        }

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
                            "product_uom": self.product.uom_id.id,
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

    def _can(self, picking, level):
        picking.invalidate_recordset(["can_review"])
        return picking.with_user(self.users[level]).can_review

    def test_n3_alone_approves_a_three_level_reception(self):
        picking = self._reception()
        self.assertEqual(len(picking.review_ids), 3)
        self.assertTrue(self._can(picking, "n3"), "le N3 agit sans attendre N1")
        picking.with_user(self.users["n3"]).validate_tier()
        picking.invalidate_recordset(["validation_status", "validated"])
        self.assertEqual(picking.validation_status, "validated")
        self.assertEqual(set(picking.review_ids.mapped("status")), {"approved"})
        self.assertEqual(picking.review_ids.done_by, self.users["n3"])

    def test_n3_alone_approves_an_expedition(self):
        picking = self._expedition()
        self.assertEqual(len(picking.review_ids), 2)
        picking.with_user(self.users["n3"]).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")

    def test_in_place_approvals_are_traced(self):
        picking = self._reception()
        picking.with_user(self.users["n3"]).validate_tier()
        n3_group = self.env.ref("wms_picking_workflow.group_n3_resp_logistique")
        in_place = picking.review_ids.filtered(
            lambda review: review.definition_id.reviewer_group_id != n3_group
        )
        self.assertEqual(len(in_place), 2)
        for review in in_place:
            self.assertIn("à la place de", review.comment)
        own = picking.review_ids - in_place
        self.assertFalse(own.comment, "son propre palier n'est pas « à la place »")
        self.assertTrue(
            picking.message_ids.filtered(lambda m: "à la place de" in (m.body or "")),
            "le fil de discussion garde la décision",
        )

    def test_n3_after_n1_replaces_only_n2(self):
        picking = self._reception()
        picking.with_user(self.users["n1"]).validate_tier()
        picking.with_user(self.users["n3"]).validate_tier()
        n1 = picking.review_ids.filtered(
            lambda review: review.definition_id
            == self.env.ref("wms_picking_workflow.tier_def_incoming_n1")
        )
        self.assertEqual(n1.done_by, self.users["n1"])
        self.assertFalse(n1.comment)
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")

    def test_n1_still_cannot_skip_ahead(self):
        picking = self._reception()
        picking.with_user(self.users["n1"]).validate_tier()
        self.assertFalse(self._can(picking, "n1"), "N1 a fini son palier")
        picking.with_user(self.users["n1"]).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertNotEqual(picking.validation_status, "validated")

    def test_n2_replaces_n1_but_not_n3(self):
        """Logique Odoo (2026-10-03) : le N2 fait le travail du N1, tracé."""
        picking = self._reception()
        self.assertTrue(self._can(picking, "n2"), "N2 n'attend plus N1")
        picking.with_user(self.users["n2"]).validate_tier()
        by_def = {
            tier: picking.review_ids.filtered(
                lambda review, t=tier: review.definition_id
                == self.env.ref("wms_picking_workflow.tier_def_incoming_%s" % t)
            )
            for tier in ("n1", "n2", "n3")
        }
        self.assertEqual(by_def["n1"].status, "approved")
        self.assertIn("à la place de", by_def["n1"].comment)
        self.assertEqual(by_def["n1"].done_by, self.users["n2"])
        self.assertEqual(by_def["n2"].status, "approved")
        self.assertNotEqual(by_def["n3"].status, "approved", "N2 ne remplace pas N3")

    def test_picking_form_shows_the_n3_rule(self):
        arch = etree.fromstring(
            self.env["stock.picking"].get_view(view_type="form")["arch"]
        )
        for field in ("wms_n3_requis", "wms_n3_verrouille", "wms_n3_valeur_retenue"):
            self.assertTrue(arch.xpath("//field[@name='%s']" % field), field)
