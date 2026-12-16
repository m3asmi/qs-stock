# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un mouvement saisi à la main respecte la catégorie de la chambre, comme le
moteur (catégorie effective), même derrière une zone intermédiaire sans
catégorie."""
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestZoneEffectiveCategory(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Location = cls.env["stock.location"]
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock = warehouse.lot_stock_id
        cls.cat_fish, cls.cat_produce, _isolated = neutral_zone_categories(cls.env)
        cls.chamber = Location.create(
            {
                "name": "Chambre Produce (effective)",
                "usage": "internal",
                "location_id": cls.stock.id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "EFF-PRODUCE",
                "wms_chamber_type": "preparation",
                "wms_zone_category_id": cls.cat_produce.id,
            }
        )
        zone = Location.create(
            {
                "name": "Zone intermédiaire",
                "usage": "internal",
                "location_id": cls.chamber.id,
                "is_zone": True,
            }
        )
        cls.bin = Location.create(
            {"name": "Alvéole", "usage": "internal", "location_id": zone.id}
        )
        cls.fish = cls.env["product.product"].create(
            {
                "name": "Fish (effective)",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_fish.id,
            }
        )

    def test_chamber_category_reaches_a_bin_behind_an_uncategorised_zone(self):
        self.assertEqual(self.bin.zone_location_id.wms_zone_category_id.id, False)
        self.assertEqual(self.bin.wms_effective_zone_category_id, self.cat_produce)
        with self.assertRaises(ValidationError) as caught:
            self.env["stock.move"].create(
                {
                    "product_id": self.fish.id,
                    "product_uom_qty": 1.0,
                    "uom_id": self.fish.uom_id.id,
                    "location_id": self.stock.id,
                    "location_dest_id": self.bin.id,
                }
            )
        self.assertIn(self.chamber.display_name, str(caught.exception))
        self.assertIn(self.cat_produce.name, str(caught.exception))

    def test_chamber_reclassification_sees_stock_behind_an_uncategorised_zone(self):
        """Décision du 22 octobre 2026 : la recatégorisation d'une chambre voit
        le stock de ses alvéoles par la même résolution que le mouvement."""
        self.chamber.wms_zone_category_id = False
        self.env["stock.quant"]._update_available_quantity(self.fish, self.bin, 1.0)
        with self.assertRaises(ValidationError) as caught:
            self.chamber.wms_zone_category_id = self.cat_produce
        self.assertIn(self.bin.display_name, str(caught.exception))
        self.assertIn(self.fish.display_name, str(caught.exception))
