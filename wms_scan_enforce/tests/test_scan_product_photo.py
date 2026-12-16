# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Photo de l'article sur l'écran de scan.

Cet affichage est obligatoire, à la réception
comme à l'expédition : c'est la mesure corrective contre le risque « erreur
d'identification produit similaire ». La photo existait sur la fiche
article et sur le bon de livraison ; elle manquait à l'écran de scan.
"""
import ast
import base64

from odoo.tests.common import TransactionCase

#: Un PNG 1×1 valide — le plus petit contenu qu'Odoo accepte comme image.
PIXEL_PNG = base64.b64encode(
    base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
        "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    )
).decode()


class TestScanProductPhoto(TransactionCase):
    """La photo doit atteindre l'assistant de scan réellement utilisé."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # wms_onssa_ma impose une catégorie sanitaire sur toute marchandise
        # stockable : un article de test sans catégorie est refusé, comme en
        # production.
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Scan Photo Category", "code": "SCAN_PHOTO_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Cream cheese premium",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
                "image_1920": PIXEL_PNG,
            }
        )

    def test_photo_field_reaches_the_picking_scan_wizard(self):
        """Réception et expédition passent par cet assistant : la photo y est."""
        wizard_model = self.env["wiz.stock.barcodes.read.picking"]
        self.assertIn(
            "wms_product_image",
            wizard_model._fields,
            "Sans ce champ sur l'assistant de scan des transferts, la photo "
            "n'atteint ni la réception ni l'expédition",
        )

    def test_photo_follows_the_scanned_product(self):
        """La photo affichée est bien celle de l'article scanné."""
        wizard = self.env["wiz.stock.barcodes.read.picking"].new(
            {"product_id": self.product.id}
        )
        self.assertTrue(
            wizard.wms_product_image,
            "Un article porteur d'une image doit afficher sa photo au scan",
        )
        self.assertEqual(wizard.wms_product_image, self.product.image_128)

    def test_photo_is_empty_without_product(self):
        """Avant le premier scan, aucune photo — et aucune erreur."""
        wizard = self.env["wiz.stock.barcodes.read.picking"].new({})
        self.assertFalse(wizard.wms_product_image)

    def test_photo_is_rendered_on_the_scan_screen(self):
        """Le champ doit être dans la vue, pas seulement dans le modèle.

        Un champ présent au modèle mais absent de l'écran ne montre rien à
        l'opérateur : c'est l'écran que la règle vise.
        """
        arch = self.env["wiz.stock.barcodes.read.picking"].get_view(
            self.env.ref("stock_barcodes.view_stock_barcodes_read_picking_form").id
        )["arch"]
        self.assertIn(
            "wms_product_image",
            arch,
            "La photo doit apparaître sur l'écran de scan des transferts",
        )

    def test_products_without_photo_action_filters_effective_variant_image(self):
        action = self.env.ref("wms_scan_enforce.wms_products_without_photo_action")
        self.assertEqual(action.res_model, "product.product")
        domain = ast.literal_eval(action.domain)
        missing = self.env["product.product"].create(
            {"name": "Photo missing", "wms_zone_category_id": self.category.id}
        )
        variant_photo = self.env["product.product"].create(
            {
                "name": "Variant photo",
                "wms_zone_category_id": self.category.id,
                "image_variant_1920": PIXEL_PNG,
            }
        )
        found = self.env["product.product"].search(domain)
        self.assertIn(missing, found)
        self.assertNotIn(self.product, found)
        self.assertNotIn(variant_photo, found)

    def test_products_without_photo_menu_is_for_stock_managers(self):
        menu = self.env.ref("wms_scan_enforce.wms_products_without_photo_menu")
        self.assertEqual(
            menu.parent_id,
            self.env.ref("stock.menu_product_in_config_stock"),
        )
        self.assertEqual(
            menu.group_ids,
            self.env.ref("stock.group_stock_manager"),
        )
        self.assertEqual(
            menu.action,
            self.env.ref("wms_scan_enforce.wms_products_without_photo_action"),
        )
