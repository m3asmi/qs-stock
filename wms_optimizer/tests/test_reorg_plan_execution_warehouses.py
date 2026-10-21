# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Exécution d'un plan dont les lignes couvrent plusieurs entrepôts.

Un plan est propre à une société, pas à un entrepôt : chaque mouvement passe
par le type d'opération interne de l'entrepôt de son emplacement source, dans
un transfert par entrepôt.
"""
from odoo.tests.common import TransactionCase, tagged


@tagged("-at_install", "post_install")
class TestReorgPlanExecutionWarehouses(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Location = cls.env["stock.location"]
        cls.wh_a = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.wh_b = cls.env["stock.warehouse"].create(
            {"name": "Entrepôt B (test)", "code": "WHB"}
        )
        cls.cat = cls.env["wms.zone.category"].create(
            {"name": "Catégorie test entrepôts", "code": "TEST_WH_CAT"}
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article test entrepôts",
                "is_storable": True,
                "wms_zone_category_id": cls.cat.id,
            }
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client (test WH)"})
        cls.locs = {}
        for warehouse in (cls.wh_a, cls.wh_b):
            cls.locs[warehouse] = Location.create(
                [
                    {
                        "name": "WHT-%s-%d" % (warehouse.code, i),
                        "usage": "internal",
                        "location_id": warehouse.lot_stock_id.id,
                    }
                    for i in (1, 2)
                ]
            )

    def _pallet(self, location, name):
        package = self.env["stock.package"].create({"name": name})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "quantity": 5,
                "package_id": package.id,
                "owner_id": self.owner.id,
            }
        )
        return self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat.id,
                "carton_qty": 5,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )

    def test_each_move_uses_its_warehouse_internal_type(self):
        lines = []
        for index, warehouse in enumerate((self.wh_a, self.wh_b)):
            source, dest = self.locs[warehouse]
            pallet = self._pallet(source, "WHT-PK-%d" % index)
            lines.append(
                (
                    0,
                    0,
                    {
                        "pallet_id": pallet.id,
                        "source_location_id": source.id,
                        "dest_location_id": dest.id,
                        "reason": "test",
                    },
                )
            )
        plan = self.env["wms.reorg.plan"].create(
            {"plan_type": "release_room", "line_ids": lines}
        )
        plan.action_accept()
        pickings = plan.action_execute()
        self.assertEqual(len(pickings), 2, "un transfert par entrepôt attendu")
        for line in plan.line_ids:
            warehouse = line.source_location_id.warehouse_id
            self.assertEqual(
                line.move_id.picking_id.picking_type_id,
                warehouse.int_type_id,
                "le mouvement de %s passe par le type d'un autre entrepôt"
                % warehouse.code,
            )
            self.assertEqual(line.move_id.picking_id.location_id, line.source_location_id)
        self.assertEqual(plan.state, "in_progress")
