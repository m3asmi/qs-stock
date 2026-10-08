# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le circuit s'exécute du bas vers le haut : N1, puis N2, puis N3.

``base_tier_validation`` compose les paliers par rang de définition
**décroissant** : le rang le plus haut est demandé en premier. Constaté sur
la base de recette le 2026-09-23 : avec N1=10 et N3=30, le responsable logistique
était sollicité avant le magasinier.
"""

from odoo.tests.common import TransactionCase

from .test_wms_picking_workflow import _wms_category_vals


class TestTierOrder(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Le mode « toujours » exige N3 sur toute réception : le circuit
        # complet est composé, quel que soit le seuil livré.
        cls.env.company.write({"wms_n3_mode": "toujours", "wms_seuil_n3": 0.0})
        cls.warehouse = cls.env.ref("stock.warehouse0")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article ordre du circuit",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        # Un valideur par étape, dans le groupe de son opération : depuis le
        # 2026-10-08, les expéditions ont leurs propres groupes de validation.
        cls.users = {
            (prefix, level): cls.env["res.users"].create(
                {
                    "name": "Ordre %s %s" % (prefix, level),
                    "login": "ordre_circuit_%s_%s" % (prefix, level),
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
            for prefix, level, group in (
                ("incoming", "n1", "group_n1_magasinier"),
                ("incoming", "n2", "group_n2_chef_entrepot"),
                ("incoming", "n3", "group_n3_resp_logistique"),
                ("outgoing", "n1", "group_shipping_first_check"),
                ("outgoing", "n2", "group_shipping_second_check"),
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

    def _assert_climbs(self, picking, prefix, levels):
        picking.request_validation()
        expected = [
            self.env.ref("wms_picking_workflow.tier_def_%s_%s" % (prefix, level))
            for level in levels
        ]
        self.assertEqual(
            list(picking.review_ids.sorted("sequence").definition_id), expected
        )
        # Un palier supérieur peut approuver à la place des paliers inférieurs
        # de la même opération (N3 depuis le 2026-09-23, tout palier supérieur
        # depuis le 2026-10-03, test_n3_in_place) : seul le premier contrôle,
        # que rien ne précède, garde un ordre strict, éprouvé par
        # test_n1_still_cannot_skip_ahead et
        # test_shipping_first_check_cannot_skip_ahead.
        # Ici, chaque palier approuve le sien, dans l'ordre du circuit.
        for level in levels:
            user = self.users[prefix, level]
            picking.invalidate_recordset(["can_review"])
            self.assertTrue(picking.with_user(user).can_review)
            picking.with_user(user).validate_tier()
        picking.invalidate_recordset(["validation_status"])
        self.assertEqual(picking.validation_status, "validated")

    def test_reception_climbs_n1_n2_n3(self):
        picking = self._picking(
            self.warehouse.in_type_id,
            self.env.ref("stock.stock_location_suppliers"),
            self.warehouse.lot_stock_id,
        )
        self._assert_climbs(picking, "incoming", ["n1", "n2", "n3"])

    def test_expedition_climbs_n1_n2(self):
        picking = self._picking(
            self.warehouse.out_type_id,
            self.warehouse.lot_stock_id,
            self.env.ref("stock.stock_location_customers"),
        )
        self._assert_climbs(picking, "outgoing", ["n1", "n2"])
