# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Zone de quarantaine (décision du 11 octobre 2026).

La zone d'une réception est la zone relais ``quarantaine`` de l'entrepôt de
sa destination. Une palette en quarantaine ne se réserve que depuis cette
zone : c'est par là qu'elle sera libérée ou rendue à son client.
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

    def _outgoing(self, source, quantity):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.env.ref("stock.picking_type_out").id,
                "location_id": source.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": quantity,
                "location_id": source.id,
                "location_dest_id": picking.location_dest_id.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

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

    def test_quarantined_pallet_is_reserved_only_from_the_zone(self):
        pallet, package = self._place_pallet(self.quarantaine)
        pallet.state = "stored"
        pallet._wms_set_quarantined()

        from_stock = self._outgoing(self.stock, 10.0)
        self.assertFalse(from_stock.move_ids.move_line_ids)
        self.assertNotEqual(from_stock.move_ids.state, "assigned")

        from_zone = self._outgoing(self.quarantaine, 10.0)
        self.assertEqual(from_zone.move_ids.state, "assigned")
        self.assertEqual(from_zone.move_ids.move_line_ids.package_id, package)

    def test_source_moved_out_of_the_zone_cannot_ship_the_pallet(self):
        """Réservée depuis la zone, puis source déplacée vers le stock : la
        validation refuse la palette en quarantaine."""
        pallet, package = self._place_pallet(self.quarantaine)
        pallet.state = "stored"
        pallet._wms_set_quarantined()
        move = self._outgoing(self.quarantaine, 10.0).move_ids
        self.assertEqual(move.move_line_ids.package_id, package)
        move.write({"location_id": self.stock.id})
        self.assertEqual(move.move_line_ids.package_id, package)
        move.move_line_ids.picked = True
        with self.assertRaisesRegex(UserError, pallet.name):
            move._action_done()
