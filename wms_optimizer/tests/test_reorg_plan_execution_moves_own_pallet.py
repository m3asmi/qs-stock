# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Exécution d'un plan : chaque ligne déplace sa propre palette.

Une ligne de plan déplace une palette. Son transfert porte le stock de cette
palette (colis, lot, propriétaire) et rien d'autre, quoi que contienne par
ailleurs l'emplacement source ; le plan s'exécute dans sa propre société.
"""
from datetime import datetime

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged("-at_install", "post_install")
class TestReorgPlanExecutionMovesOwnPallet(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.wh_stock = warehouse.lot_stock_id
        cls.cat = cls.env["wms.zone.category"].create(
            {"name": "Catégorie test exécution", "code": "TEST_EXEC_CAT"}
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.product = cls.env["product.product"].create(
            {
                "name": "Poisson congelé (test)",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.cat.id,
            }
        )
        cls.owner_a = cls.env["res.partner"].create({"name": "Client A (test)"})
        cls.owner_b = cls.env["res.partner"].create({"name": "Client B (test)"})
        chamber = cls.Location.create(
            {
                "name": "Chambre test exécution",
                "usage": "internal",
                "location_id": cls.wh_stock.id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "TEX",
                "wms_chamber_type": "storage",
                "wms_wall_position": 998,
                "wms_zone_category_id": cls.cat.id,
            }
        )
        zone = cls.Location.create(
            {
                "name": "Zone test exécution",
                "usage": "internal",
                "location_id": chamber.id,
                "is_zone": True,
            }
        )
        cls.source, cls.dest, cls.other = cls.Location.create(
            [
                {
                    "name": "TEX-%d" % i,
                    "usage": "internal",
                    "location_id": zone.id,
                    "wms_depth_position": i,
                }
                for i in (1, 2, 3)
            ]
        )

    def _pallet(self, location, owner, lot_name, qty, in_date):
        lot = self.env["stock.lot"].create(
            {"name": lot_name, "product_id": self.product.id}
        )
        package = self.env["stock.package"].create({"name": "TEX-%s" % lot_name})
        quant = self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "quantity": qty,
                "lot_id": lot.id,
                "package_id": package.id,
                "owner_id": owner.id,
            }
        )
        quant.in_date = in_date
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat.id,
                "carton_qty": int(qty),
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        return pallet, lot

    def _plan(self, pallet, source, dest):
        plan = self.env["wms.reorg.plan"].create(
            {
                "plan_type": "release_room",
                "line_ids": [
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
                ],
            }
        )
        plan.action_accept()
        return plan

    def _quants(self, package):
        return self.env["stock.quant"].search([("package_id", "=", package.id)])

    def _validate(self, picking):
        for line in picking.move_line_ids:
            line.picked = True
        picking.with_context(skip_backorder=True).button_validate()

    def _assert_no_negative_quant(self):
        negative = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id), ("quantity", "<", 0)]
        )
        self.assertFalse(
            negative,
            "quants négatifs : %s"
            % [
                (
                    q.location_id.name,
                    q.package_id.name,
                    q.lot_id.name,
                    q.owner_id.name,
                    q.quantity,
                )
                for q in negative
            ],
        )

    def test_execution_moves_its_own_lot_when_source_holds_two_lots(self):
        """Même client, même article, deux lots dans un emplacement profond.

        Le plan déplace la palette la plus récente ; le FIFO réserverait le
        lot le plus ancien.
        """
        older, older_lot = self._pallet(
            self.source, self.owner_a, "LOT-OLD", 10, datetime(2026, 1, 1)
        )
        younger, younger_lot = self._pallet(
            self.source, self.owner_a, "LOT-NEW", 10, datetime(2026, 6, 1)
        )
        plan = self._plan(younger, self.source, self.dest)
        picking = plan.action_execute()
        self.assertEqual(
            [(ml.package_id, ml.lot_id) for ml in picking.move_line_ids],
            [(younger.package_id, younger_lot)],
            "le transfert a réservé un autre lot que celui de la palette : %s"
            % [
                (ml.package_id.name, ml.lot_id.name, ml.quantity)
                for ml in picking.move_line_ids
            ],
        )
        self._validate(picking)
        self._assert_no_negative_quant()
        moved = self._quants(younger.package_id).filtered(lambda q: q.quantity > 0)
        self.assertEqual(moved.location_id, self.dest)
        self.assertEqual(moved.lot_id, younger_lot, "la palette a changé de lot")
        kept = self._quants(older.package_id).filtered(lambda q: q.quantity > 0)
        self.assertEqual(kept.location_id, self.source)
        self.assertEqual(kept.lot_id, older_lot)
        self.assertEqual(sum(kept.mapped("quantity")), 10)

    def test_execution_never_takes_another_clients_stock(self):
        """Deux clients partagent un emplacement ; le plan déplace la palette de B."""
        self._pallet(self.source, self.owner_a, "LOT-A", 10, datetime(2026, 1, 1))
        pallet_b, _lot_b = self._pallet(
            self.source, self.owner_b, "LOT-B", 10, datetime(2026, 6, 1)
        )
        plan = self._plan(pallet_b, self.source, self.dest)
        picking = plan.action_execute()
        self.assertEqual(
            picking.move_line_ids.owner_id,
            self.owner_b,
            "le transfert de la palette de B a réservé : %s"
            % [
                (ml.package_id.name, ml.lot_id.name, ml.owner_id.name, ml.quantity)
                for ml in picking.move_line_ids
            ],
        )
        self._validate(picking)
        self._assert_no_negative_quant()
        at_dest = self.env["stock.quant"].search(
            [("location_id", "=", self.dest.id), ("quantity", ">", 0)]
        )
        self.assertEqual(at_dest.owner_id, self.owner_b, "le stock du client A a bougé")
        at_source = self.env["stock.quant"].search(
            [("location_id", "=", self.source.id), ("quantity", ">", 0)]
        )
        self.assertEqual(at_source.owner_id, self.owner_a)
        self.assertEqual(sum(at_source.mapped("quantity")), 10)

    def test_stale_plan_does_not_move_another_pallet(self):
        """La palette a quitté sa source après le plan ; une autre a pris sa place."""
        planned, _lot = self._pallet(
            self.source, self.owner_a, "LOT-P", 10, datetime(2026, 1, 1)
        )
        plan = self._plan(planned, self.source, self.dest)
        # La palette planifiée est déplacée à la main (colis entier).
        planned.package_id.quant_ids.sudo().write({"location_id": self.other.id})
        self.env.invalidate_all()
        newcomer, newcomer_lot = self._pallet(
            self.source, self.owner_a, "LOT-N", 10, datetime(2026, 6, 1)
        )
        with self.assertRaises(UserError):
            plan.action_execute()
        kept = self._quants(newcomer.package_id).filtered(lambda q: q.quantity > 0)
        self.assertEqual(kept.location_id, self.source, "la palette arrivée a bougé")
        self.assertEqual(kept.lot_id, newcomer_lot)

    def test_pallet_reserved_by_another_transfer_is_not_reserved_twice(self):
        """Une autre sortie réserve 4 des 10 unités de la palette après le
        plan : l'exécution est refusée, la réservation reste à 4."""
        pallet, _lot = self._pallet(
            self.source, self.owner_a, "LOT-R", 10, datetime(2026, 1, 1)
        )
        plan = self._plan(pallet, self.source, self.dest)
        quant = self._quants(pallet.package_id).filtered(lambda q: q.quantity > 0)
        quant.sudo().reserved_quantity = 4
        with self.assertRaises(UserError):
            plan.action_execute()
        self.assertEqual(quant.reserved_quantity, 4)

    def test_plan_of_second_company_executes_in_its_company(self):
        """Un plan de la société 2 crée son transfert avec le type d'opération
        de la société 2."""
        company = self.env["res.company"].create({"name": "Société 2 (test)"})
        self.env.user.company_ids |= company
        env2 = self.env(
            context=dict(self.env.context, allowed_company_ids=[company.id])
        )
        warehouse = env2["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        stock2 = warehouse.lot_stock_id
        source, dest = env2["stock.location"].create(
            [
                {"name": "C2-%d" % i, "usage": "internal", "location_id": stock2.id}
                for i in (1, 2)
            ]
        )
        package = env2["stock.package"].create(
            {"name": "TEX-C2", "company_id": company.id}
        )
        lot = env2["stock.lot"].create(
            {"name": "LOT-C2", "product_id": self.product.id, "company_id": company.id}
        )
        env2["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": source.id,
                "quantity": 5,
                "lot_id": lot.id,
                "package_id": package.id,
                "owner_id": self.owner_a.id,
            }
        )
        pallet = env2["wms.pallet"].create(
            {
                "owner_id": self.owner_a.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat.id,
                "carton_qty": 5,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
                "company_id": company.id,
            }
        )
        plan = env2["wms.reorg.plan"].create(
            {
                "plan_type": "release_room",
                "company_id": company.id,
                "line_ids": [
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
                ],
            }
        )
        plan.action_accept()
        picking = plan.action_execute()
        self.assertEqual(picking.company_id, company)
        self.assertEqual(picking.picking_type_id.company_id, company)
