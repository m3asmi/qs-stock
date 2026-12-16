# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""« Une sortie naît d'une demande » ne vaut que pour une société 3PL.

Une base peut porter une société d'un autre métier : un utilisateur de stock y
crée et valide une livraison comme avec Odoo seul, sans demande de sortie ni
dérogation motivée. La société principale de la base de test est cochée 3PL par
l'installation de ``wms_security`` ; la société B créée ici ne l'est pas.
"""

from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged


# Même position que TestDirectDeliveryLock : sous les gardes de tous les
# modules installés (stratégie de préparation, scan, circuit d'approbation).
@tagged("post_install", "-at_install")
class TestCompanyScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B sans demande"})
        cls.warehouse_b = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_b.id)], limit=1
        )
        cls.client = cls.env["res.partner"].create({"name": "Client Société B"})
        vals = {"name": "Article société B sortie", "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"]
                .create({"name": "Catégorie société B", "code": "SCOPE_OUTBOUND"})
                .id
            )
        cls.product = cls.env["product.product"].create(vals)
        # Un utilisateur de stock des deux sociétés, sans rôle logistique.
        cls.user = new_test_user(
            cls.env,
            login="magasinier_societe_b",
            groups="stock.group_stock_user",
            company_id=cls.company_b.id,
            company_ids=[(6, 0, (cls.company_a | cls.company_b).ids)],
        )

    def _delivery(self, picking_type, company):
        """Une livraison créée par l'utilisateur, sans demande ni motif, la
        société du transfert en tête des sociétés permises."""
        allowed = [company.id] + (self.user.company_ids - company).ids
        return (
            self.env["stock.picking"]
            .with_user(self.user)
            .with_context(allowed_company_ids=allowed)
            .create(
                {
                    "picking_type_id": picking_type.id,
                    "partner_id": self.client.id,
                    "owner_id": self.client.id,
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product.id,
                                "product_uom_qty": 5.0,
                                "uom_id": self.product.uom_id.id,
                                "location_id": picking_type.default_location_src_id.id,
                                "location_dest_id": picking_type.default_location_dest_id.id,
                            },
                        )
                    ],
                }
            )
        )

    def test_b_delivers_without_outbound_request(self):
        """Sur B, la livraison hors demande se crée et se valide."""
        self.assertFalse(self.company_b.wms_3pl)
        out_type = self.warehouse_b.out_type_id
        # Le stock du client dans l'entrepôt de B.
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.warehouse_b.lot_stock_id, 5.0, owner_id=self.client
        )
        picking = self._delivery(out_type, self.company_b)
        self.assertEqual(picking.company_id, self.company_b)
        self.assertFalse(picking.wms_outbound_request_id)
        picking._wms_check_delivery_origin()
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.state, "assigned")
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def test_a_still_requires_an_outbound_request(self):
        with self.assertRaisesRegex(ValidationError, "client request"):
            self._delivery(self.env.ref("stock.picking_type_out"), self.company_a)
