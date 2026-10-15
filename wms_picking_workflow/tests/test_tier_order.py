# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le circuit s'exécute dans l'ordre : la validation de la réception, puis la
validation finale ; l'expédition n'a qu'une validation (2026-10-15).

``base_tier_validation`` compose les paliers par rang de définition
**décroissant** : le rang le plus haut est demandé en premier. Constaté sur
la base de recette le 2026-09-23 : avec les rangs à l'envers, le dernier palier
était sollicité avant le premier.
"""

from odoo.tests.common import TransactionCase

from .test_wms_picking_workflow import _wms_category_vals


class TestTierOrder(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Le mode « toujours » exige la validation finale sur toute réception :
        # le circuit complet est composé, quel que soit le seuil livré.
        cls.env.company.write({"wms_n3_mode": "toujours", "wms_seuil_n3": 0.0})
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article ordre du circuit",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        # Un valideur par étape, dans le groupe de son opération : les
        # expéditions ont leur propre groupe de validation.
        cls.users = {
            step: cls.env["res.users"].create(
                {
                    "name": "Ordre %s" % step,
                    "login": "ordre_circuit_%s" % step,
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
            for step, group in (
                ("reception", "group_n2_chef_entrepot"),
                ("final", "group_n3_resp_logistique"),
                ("shipment", "group_shipping_second_check"),
            )
        }

    def _picking(self, picking_type, source, destination):
        return self.env["stock.picking"].create(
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

    def _assert_climbs(self, picking, steps):
        """``steps`` : (palier, valideur), dans l'ordre attendu du circuit."""
        picking.request_validation()
        expected = [
            self.env.ref("wms_picking_workflow.%s" % tier) for tier, _step in steps
        ]
        self.assertEqual(
            list(picking.review_ids.sorted("sequence").definition_id), expected
        )
        # La validation finale peut approuver à la place de la validation de
        # la réception (test_n3_in_place) ; la validation de la réception garde
        # l'ordre strict, éprouvé par
        # test_reception_validation_does_not_replace_the_final.
        # Ici, chaque palier approuve le sien, dans l'ordre du circuit.
        for _tier, step in steps:
            user = self.users[step]
            picking.invalidate_recordset(["can_review"])
            self.assertTrue(picking.with_user(user).can_review)
            picking.with_user(user).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")

    def test_reception_climbs_to_the_final_validation(self):
        picking = self._picking(
            self.warehouse.in_type_id,
            self.env.ref("stock.stock_location_suppliers"),
            self.warehouse.lot_stock_id,
        )
        self._assert_climbs(
            picking,
            [("tier_def_incoming_n2", "reception"), ("tier_def_incoming_n3", "final")],
        )

    def test_expedition_has_one_step(self):
        picking = self._picking(
            self.warehouse.out_type_id,
            self.warehouse.lot_stock_id,
            self.env.ref("stock.stock_location_customers"),
        )
        self._assert_climbs(picking, [("tier_def_outgoing_n2", "shipment")])
