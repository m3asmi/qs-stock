# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une société qui n'est pas logistique 3PL reçoit comme avec Odoo seul.

Ses entrepôts gardent des réceptions et livraisons sans restriction de
propriétaire, et sa réception sans propriétaire se valide. Devenue 3PL, ses
entrepôts sont restreints au client, comme à l'installation.
"""

from odoo.tests.common import TransactionCase, tagged


@tagged("at_install", "-post_install")
class TestOwnerAccountingCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société hors 3PL"})
        # La société B d'abord : ses mouvements prennent sa société.
        cls.env = cls.env(
            context=dict(
                cls.env.context,
                allowed_company_ids=[cls.company_b.id, cls.company_a.id],
            )
        )
        cls.warehouse_b = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_b.id)], limit=1
        )
        cls.product = cls.env["product.product"].create(
            {"name": "Article hors 3PL", "type": "consu", "is_storable": True}
        )

    def test_flags_of_the_two_companies(self):
        self.assertTrue(self.company_a.wms_3pl)
        self.assertFalse(self.company_b.wms_3pl)
        self.assertTrue(self.warehouse_b)

    def test_warehouse_outside_3pl_keeps_odoo_behaviour(self):
        self.assertEqual(
            self.warehouse_b.in_type_id.owner_restriction, "standard_behavior"
        )
        self.assertEqual(
            self.warehouse_b.out_type_id.owner_restriction, "standard_behavior"
        )

    def test_receipt_outside_3pl_validates_without_owner(self):
        supplier = self.env.ref("stock.stock_location_suppliers")
        stock = self.warehouse_b.lot_stock_id
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse_b.in_type_id.id,
                "location_id": supplier.id,
                "location_dest_id": stock.id,
                "move_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 3.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": supplier.id,
                            "location_dest_id": stock.id,
                        },
                    )
                ],
            }
        )
        self.assertEqual(picking.company_id, self.company_b)
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.quantity = 3.0
        self.assertFalse(picking.move_line_ids.owner_id)
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def test_leaving_3pl_releases_its_warehouses(self):
        self.company_b.wms_3pl = True
        self.company_b.wms_3pl = False
        self.assertEqual(
            self.warehouse_b.in_type_id.owner_restriction, "standard_behavior"
        )
        self.assertEqual(
            self.warehouse_b.out_type_id.owner_restriction, "standard_behavior"
        )

    def test_becoming_3pl_restricts_its_warehouses_only(self):
        company_c = self.env["res.company"].create({"name": "Société C hors 3PL"})
        warehouse_c = self.env["stock.warehouse"].search(
            [("company_id", "=", company_c.id)], limit=1
        )
        self.company_b.wms_3pl = True
        self.assertEqual(
            self.warehouse_b.in_type_id.owner_restriction, "picking_partner"
        )
        self.assertEqual(
            self.warehouse_b.out_type_id.owner_restriction, "picking_partner"
        )
        self.assertEqual(warehouse_c.in_type_id.owner_restriction, "standard_behavior")
