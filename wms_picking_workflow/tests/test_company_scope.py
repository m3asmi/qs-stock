# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le circuit d'approbation ne vaut que pour une société logistique 3PL.

Les paliers ne portent pas de société et ne visent que les transferts d'une
société cochée ``res.company.wms_3pl`` : une autre société de la base reçoit
comme avec Odoo seul.
"""

from odoo.tests.common import TransactionCase

from .test_wms_picking_workflow import _wms_category_vals

TIERS = (
    "wms_picking_workflow.tier_def_incoming_n2",
    "wms_picking_workflow.tier_def_incoming_n3",
    "wms_picking_workflow.tier_def_outgoing_n2",
)


class TestCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_3pl = cls.env.company
        # Odoo crée l'entrepôt et ses types d'opération avec la société.
        cls.company_other = cls.env["res.company"].create({"name": "Société hors 3PL"})
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article circuit sociétés",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

    def _make_reception(self, company):
        env = self.env(context=dict(self.env.context, allowed_company_ids=company.ids))
        warehouse = env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1)
        stock = warehouse.lot_stock_id
        picking = env["stock.picking"].create(
            {
                "picking_type_id": warehouse.in_type_id.id,
                "location_id": self.supplier.id,
                "location_dest_id": stock.id,
                "wms_valeur_declaree": 1000.0,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 1.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier.id,
                            "location_dest_id": stock.id,
                        },
                    )
                ],
            }
        )
        picking.action_confirm()
        return picking

    def test_reception_outside_3pl_is_validated_without_review(self):
        self.assertFalse(self.company_other.wms_3pl)
        picking = self._make_reception(self.company_other)
        self.assertFalse(picking.wms_n3_requis)
        self.assertFalse(picking.need_validation)
        picking.move_ids.quantity = 1.0
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.review_ids)

    def test_lock_set_before_requires_nothing_outside_3pl(self):
        """Un verrou N3 posé avant que la société soit hors 3PL n'exige plus
        la validation finale ; dans la société 3PL, il l'exige toujours."""
        picking = self._make_reception(self.company_other)
        picking.wms_n3_verrouille = True
        self.assertFalse(picking.wms_n3_requis)
        picking = self._make_reception(self.company_3pl)
        picking.wms_n3_verrouille = True
        self.assertTrue(picking.wms_n3_requis)

    def test_leaving_3pl_releases_open_reviews(self):
        """Décochée, la société voit ses réceptions ouvertes libérées des
        demandes d'approbation en attente ; elles se valident comme avec Odoo
        seul."""
        company = self.env["res.company"].create(
            {"name": "Société quittant le 3PL", "wms_3pl": True}
        )
        picking = self._make_reception(company)
        picking.request_validation()
        self.assertTrue(picking.review_ids)
        company.wms_3pl = False
        self.assertFalse(picking.review_ids)
        picking.move_ids.quantity = 1.0
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def test_reception_of_3pl_company_keeps_the_circuit(self):
        picking = self._make_reception(self.company_3pl)
        self.assertTrue(picking.need_validation)

    def test_review_carries_the_company_of_its_reception(self):
        """Le palier n'a pas de société ; sa demande prend celle du bon, que
        la règle multisociété cache aux autres sociétés."""
        company = self.env["res.company"].create(
            {"name": "Seconde société 3PL", "wms_3pl": True}
        )
        picking = self._make_reception(company)
        picking.request_validation()
        self.assertTrue(picking.review_ids)
        self.assertEqual(picking.review_ids.company_id, company)
        # Hors du mode superutilisateur, qui passe les règles.
        reviews = (
            self.env["tier.review"]
            .with_user(self.env.ref("base.user_admin"))
            .with_context(allowed_company_ids=self.company_3pl.ids)
        )
        self.assertFalse(reviews.search([("id", "in", picking.review_ids.ids)]))

    def test_tier_definitions_carry_no_company(self):
        for xmlid in TIERS:
            with self.subTest(tier=xmlid):
                self.assertFalse(self.env.ref(xmlid).company_id)
