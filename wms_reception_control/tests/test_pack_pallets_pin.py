# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Pin: ``stock.picking._wms_pack_pallets`` gives each pallet without a package
its own, named after it; a pallet that has one keeps it."""

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPackPalletsPin(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Pin Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Pin Category", "code": "PIN_PACK_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Pin Product",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        vals = {
            "picking_type_id": cls.env.ref("stock.warehouse0").in_type_id.id,
            "location_id": cls.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": cls.env.ref("stock.stock_location_stock").id,
            "owner_id": cls.owner.id,
        }
        if "wms_valeur_declaree" in cls.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100.0
        cls.picking = cls.env["stock.picking"].create(vals)

    def test_each_unpacked_pallet_gets_one_package_named_after_it(self):
        pallets = self.env["wms.pallet"].create(
            [
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "sanitary_category_id": self.category.id,
                    "dimension_id": self.dimension.id,
                    "carton_qty": cartons,
                }
                for cartons in (10, 8, 6)
            ]
        )
        kept = self.env["stock.package"].create({"name": "PIN-KEPT"})
        pallets[1].package_id = kept
        packages_before = self.env["stock.package"].search_count([])
        self.picking._wms_pack_pallets(pallets)
        self.assertEqual(
            self.env["stock.package"].search_count([]) - packages_before,
            2,
            "exactly one package created per pallet without one",
        )
        self.assertEqual(pallets[1].package_id, kept, "a packed pallet keeps its package")
        self.assertEqual(kept.name, "PIN-KEPT")
        new = pallets[0] | pallets[2]
        self.assertEqual(len(new.package_id), 2, "no package shared")
        for pallet in new:
            self.assertTrue(pallet.package_id, pallet.name)
            self.assertEqual(pallet.package_id.name, pallet.name)
            self.assertEqual(
                self.env["wms.pallet"].search([("package_id", "=", pallet.package_id.id)]),
                pallet,
                "the pallet links to its package",
            )
