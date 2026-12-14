# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Ouvrir l'écran de scan d'une sortie prête garde sa réservation.

Constat du 01/11/2026 (ligne 151 de la liste du client) : l'ouverture remettait la
quantité des lignes à 0, la palette se libérait et un second bon du même
client la réservait. Le scan se compte désormais dans ``qty_picked``.
"""

from datetime import date

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanKeepsReservation(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier réservation",
                "login": "magasinier.reservation",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        cls.product = cls._make_product("Article 151", "PN-151")
        cls.product.tracking = "lot"
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-151", "product_id": cls.product.id}
        )
        cls.pallet = cls._make_pallet(
            cls.product,
            40,
            owner=cls.alpha,
            expiry_date=date(2027, 5, 1),
            lot=cls.lot,
            name="P151",
        )
        cls.pallet.package_id.quant_ids.owner_id = cls.alpha

    def _exit(self, cartons):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.alpha.id,
                "owner_id": self.alpha.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": cartons,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def test_opening_the_scan_screen_keeps_the_pallet_reserved(self):
        first = self._exit(40)
        quants = self.pallet.package_id.quant_ids
        self.assertEqual(first.state, "assigned")
        self.assertEqual(sum(quants.mapped("reserved_quantity")), 40)
        first.with_user(self.picker).action_barcode_scan()
        self.assertEqual(first.state, "assigned")
        self.assertEqual(first.move_line_ids.mapped("quantity"), [40.0])
        second = self._exit(40)
        self.assertEqual(sum(quants.mapped("reserved_quantity")), 40)
        self.assertFalse(second.move_line_ids.filtered(
            lambda line: line.package_id == self.pallet.package_id
        ))
