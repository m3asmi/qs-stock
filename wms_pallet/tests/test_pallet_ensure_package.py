# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le colis d'une palette porte son nom : une seule méthode le crée.

Le listing de réception, la fiche de contrôle et l'import du stock initial
passent par ``wms.pallet._wms_ensure_package`` : l'étiquette du colis et le
code-barres de la palette portent ainsi la même valeur sur chaque chemin.
"""

from odoo.tests.common import TransactionCase


class TestPalletEnsurePackage(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client Alpha"})
        category_vals = {"name": "PEC congelés"}
        # wms_onssa_ma rend le code de la catégorie obligatoire.
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_PKG"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Sardine congelée",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")

    def _create_pallets(self, count):
        return self.env["wms.pallet"].create(
            [
                {
                    "owner_id": self.owner.id,
                    "product_id": self.product.id,
                    "sanitary_category_id": self.category.id,
                    "carton_qty": 10,
                    "dimension_id": self.dimension.id,
                }
                for _index in range(count)
            ]
        )

    def test_pallet_without_package_gets_one_named_after_it(self):
        pallet = self._create_pallets(1)
        packages = pallet._wms_ensure_package()
        self.assertEqual(len(packages), 1)
        self.assertEqual(pallet.package_id, packages)
        self.assertEqual(packages.name, pallet.name)
        # The label scans the package name, the pallet scans its barcode.
        self.assertEqual(packages.name, pallet.barcode)

    def test_pallet_with_package_keeps_it_untouched(self):
        pallet = self._create_pallets(1)
        package = self.env["stock.package"].create({"name": "PACK-KEPT"})
        pallet.package_id = package
        packages = pallet._wms_ensure_package()
        self.assertFalse(packages)
        self.assertEqual(pallet.package_id, package)
        self.assertEqual(package.name, "PACK-KEPT")

    def test_several_pallets_each_get_their_own_package(self):
        pallets = self._create_pallets(3)
        kept = self.env["stock.package"].create({"name": "PACK-KEPT"})
        pallets[1].package_id = kept
        packages = pallets._wms_ensure_package()
        self.assertEqual(len(packages), 2)
        self.assertEqual(pallets[1].package_id, kept)
        unpacked = pallets[0] | pallets[2]
        self.assertEqual(unpacked.package_id, packages)
        for pallet in unpacked:
            self.assertEqual(pallet.package_id.name, pallet.name)

    def test_empty_recordset_creates_nothing(self):
        packages = self.env["wms.pallet"]._wms_ensure_package()
        self.assertFalse(packages)
        self.assertEqual(packages._name, "stock.package")
