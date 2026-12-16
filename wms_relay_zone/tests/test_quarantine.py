# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Zone de quarantaine (décision du 11 octobre 2026).

La zone d'une réception est la zone relais ``quarantaine`` de l'entrepôt de
sa destination. Une palette en quarantaine ne quitte cette zone que par sa
libération ou son retour à son client : tout autre transfert qui l'en sort est
refusé, à la réservation, à la saisie de la ligne et à la validation.
"""

from odoo.exceptions import UserError

from .test_wms_relay_zone import TestWmsRelayZoneBase


class TestQuarantineZone(TestWmsRelayZoneBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The warehouse's own quarantine zones are the operator's data (a
        # client layer delivers one under WH/Stock): archived here, so that
        # the zone of the warehouse is the one of this test.
        cls.env["stock.location"].search(
            [
                ("warehouse_id", "=", cls.stock.warehouse_id.id),
                ("wms_is_relay_zone", "=", True),
                ("wms_relay_kind", "=", "quarantaine"),
                ("id", "!=", cls.quarantaine.id),
            ]
        ).active = False

    def _transfer(self, type_xmlid, source, destination, quantity, **picking_vals):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref(type_xmlid).id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                **picking_vals,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": quantity,
                "location_id": source.id,
                "location_dest_id": destination.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _outgoing(self, source, quantity):
        return self._transfer(
            "stock.picking_type_out",
            source,
            self.env.ref("stock.stock_location_customers"),
            quantity,
            partner_id=self.owner.id,
            owner_id=self.owner.id,
        )

    def _internal(self, source, destination, quantity):
        return self._transfer("stock.picking_type_internal", source, destination, quantity)

    def _quarantined(self):
        pallet, package = self._place_pallet(self.quarantaine)
        pallet.state = "stored"
        pallet._wms_set_quarantined()
        return pallet, package

    def test_quarantine_zone_of_the_warehouse(self):
        location_model = self.env["stock.location"]
        self.assertEqual(
            location_model._wms_quarantine_zone_for(self.stock), self.quarantaine
        )
        other_warehouse = self.env["stock.warehouse"].create(
            {"name": "Entrepôt sans quarantaine", "code": "NOQ"}
        )
        self.assertFalse(
            location_model._wms_quarantine_zone_for(other_warehouse.lot_stock_id)
        )

    def test_ordinary_transfers_do_not_reserve_the_quarantined_pallet(self):
        self._quarantined()
        for picking in (
            self._outgoing(self.stock, 10.0),
            self._outgoing(self.quarantaine, 10.0),
            self._internal(self.quarantaine, self.stock, 10.0),
        ):
            with self.subTest(picking=picking.location_id.name):
                self.assertFalse(picking.move_ids.move_line_ids)
                self.assertNotEqual(picking.move_ids.state, "assigned")

    def test_ordinary_transfers_cannot_take_the_pallet_by_hand(self):
        pallet, package = self._quarantined()
        for picking in (
            self._outgoing(self.quarantaine, 10.0),
            self._internal(self.quarantaine, self.stock, 10.0),
        ):
            move = picking.move_ids
            with (
                self.subTest(picking=picking.picking_type_id.code),
                self.assertRaisesRegex(UserError, pallet.name),
            ):
                self.env["stock.move.line"].create(
                    {
                        "move_id": move.id,
                        "picking_id": picking.id,
                        "product_id": self.product.id,
                        "uom_id": self.product.uom_id.id,
                        "location_id": self.quarantaine.id,
                        "location_dest_id": move.location_dest_id.id,
                        "package_id": package.id,
                        "quantity": 10.0,
                    }
                )
        self.assertEqual(package.location_id, self.quarantaine)

    def test_ordinary_transfers_cannot_validate_a_pallet_quarantined_since(self):
        """Réservée avant sa mise en quarantaine : la validation la refuse."""
        for make in (
            lambda: self._outgoing(self.quarantaine, 10.0),
            lambda: self._internal(self.quarantaine, self.stock, 10.0),
        ):
            pallet, package = self._place_pallet(self.quarantaine)
            pallet.state = "stored"
            picking = make()
            self.assertEqual(picking.move_line_ids.package_id, package)
            pallet._wms_set_quarantined()
            picking.move_line_ids.picked = True
            with (
                self.subTest(picking=picking.picking_type_id.code),
                self.assertRaisesRegex(UserError, pallet.name),
            ):
                picking.move_ids._action_done()
            self.assertEqual(package.location_id, self.quarantaine)

    def test_a_move_inside_the_zone_stays_allowed(self):
        pallet, package = self._quarantined()
        cell = self.env["stock.location"].create(
            {
                "name": "Cellule quarantaine",
                "usage": "internal",
                "location_id": self.quarantaine.id,
            }
        )
        picking = self._internal(self.quarantaine, cell, 10.0)
        self.assertEqual(picking.move_ids.state, "assigned")
        self.assertEqual(picking.move_line_ids.package_id, package)
        # Its destination cannot be redirected out of the zone.
        with self.assertRaisesRegex(UserError, pallet.name):
            picking.move_line_ids.location_dest_id = self.stock
        picking.move_line_ids.picked = True
        picking.move_ids._action_done()
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, cell)
        self.assertTrue(pallet.wms_quarantined)

    def test_an_inventory_adjustment_stays_allowed(self):
        pallet, package = self._quarantined()
        quant = package.quant_ids.filtered(lambda q: q.location_id == self.quarantaine)
        quant.with_context(inventory_mode=True).inventory_quantity = 6.0
        quant.action_apply_inventory()
        self.assertEqual(
            sum(
                package.quant_ids.filtered(
                    lambda q: q.location_id == self.quarantaine
                ).mapped("quantity")
            ),
            6.0,
        )
        self.assertTrue(pallet.wms_quarantined)

    def test_source_moved_out_of_the_zone_cannot_ship_the_pallet(self):
        """Réservée depuis la zone, puis source déplacée vers le stock : la
        validation refuse la palette en quarantaine."""
        pallet, package = self._place_pallet(self.quarantaine)
        pallet.state = "stored"
        move = self._outgoing(self.quarantaine, 10.0).move_ids
        self.assertEqual(move.move_line_ids.package_id, package)
        pallet._wms_set_quarantined()
        move.write({"location_id": self.stock.id})
        self.assertEqual(move.move_line_ids.package_id, package)
        move.move_line_ids.picked = True
        with self.assertRaisesRegex(UserError, pallet.name):
            move._action_done()
