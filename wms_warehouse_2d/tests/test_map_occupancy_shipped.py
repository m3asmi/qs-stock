# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le taux d'occupation du plan 2D est le stock réellement sur la position.

Une palette expédiée ne prend plus de place, même avant que le planificateur
d'Odoo ne balaie le quant vide que son colis laisse derrière lui.
"""
from odoo.tests.common import TransactionCase, tagged

from .test_wms_warehouse_map import _wms_category_vals


@tagged("at_install", "-post_install")
class TestMapOccupancyShippedPallet(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.product = cls.env["product.product"].create(
            {"name": "Map article", "is_storable": True, **_wms_category_vals(cls.env)}
        )
        cls.owner = cls.env["res.partner"].create({"name": "Map client"})
        package_type = cls.env["stock.package.type"].create(
            {"name": "Map type", "package_use": "disposable"}
        )
        category = cls.env["stock.storage.category"].create(
            {"name": "Map category", "allow_new_product": "mixed"}
        )
        cls.env["stock.storage.category.capacity"].create(
            {
                "storage_category_id": category.id,
                "package_type_id": package_type.id,
                "quantity": 4,
            }
        )
        cls.location = cls.env["stock.location"].create(
            {
                "name": "MAP-SHIP",
                "usage": "internal",
                "location_id": cls.warehouse.lot_stock_id.id,
                "corridor": "Y",
                "rack": "SHP",
                "storage_category_id": category.id,
            }
        )
        cls.packages = cls.env["stock.package"].create(
            [{"name": "MAP-SHIP-%d" % i} for i in range(2)]
        )
        for package in cls.packages:
            cls.env["stock.quant"].create(
                {
                    "product_id": cls.product.id,
                    "location_id": cls.location.id,
                    "package_id": package.id,
                    "quantity": 3.0,
                    "owner_id": cls.owner.id,
                }
            )

    def _entry(self):
        for entry in self.env["wms.warehouse.map"].get_map_data()["locations"]:
            if entry["id"] == self.location.id:
                return entry
        return None

    def test_palette_expediee_libere_sa_place(self):
        self.assertEqual(self._entry()["fill_percent"], 50, "fixture: 2 of 4 places")
        customer = self.env.ref("stock.stock_location_customers")
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.location.id,
                "location_dest_id": customer.id,
                "owner_id": self.owner.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 3,
                "location_id": self.location.id,
                "location_dest_id": customer.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        # La marchandise quitte sa palette : le colis reste dans l'entrepôt.
        picking.move_line_ids.write(
            {"package_id": self.packages[0].id, "result_package_id": False, "picked": True}
        )
        picking._action_done()
        self.assertEqual(picking.state, "done")
        on_hand = self.env["stock.quant"].search(
            [("location_id", "=", self.location.id), ("quantity", ">", 0)]
        )
        self.assertEqual(len(on_hand.package_id), 1, "fixture: one pallet left")
        self.assertEqual(
            self._entry()["fill_percent"], 25, "a shipped pallet still fills its place"
        )
