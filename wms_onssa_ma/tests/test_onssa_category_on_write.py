# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une marchandise devenue stockable après sa création porte aussi sa catégorie ONSSA.

Créé consommable, puis coché « suivre le stock » : sans catégorie, la règle de
zone l'ignorerait et il entrerait dans une chambre de poisson congelé.
"""
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged("at_install", "-post_install")
class TestOnssaCategoryOnWrite(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Category = cls.env["wms.zone.category"]
        cls.frozen_fish = Category.search([("code", "=", "PEC_CONGELES")], limit=1)
        cls.ambient = Category.search([("code", "=", "ALIMENTAIRE_AMBIANT")], limit=1)
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.chamber = cls.env["stock.location"].create(
            {
                "name": "Chambre poisson congelé",
                "usage": "internal",
                "location_id": warehouse.lot_stock_id.id,
                "wms_zone_category_id": cls.frozen_fish.id,
            }
        )
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")

    def test_an_article_made_storable_without_a_category_is_refused(self):
        article = self.env["product.product"].create({"name": "Stockable sur le tard"})
        with self.assertRaises(ValidationError):
            with self.env.cr.savepoint():
                article.is_storable = True
                self.env.flush_all()
        self.assertFalse(article.is_storable)

    def test_an_article_made_storable_later_cannot_enter_a_forbidden_chamber(self):
        """Rendu stockable avec sa catégorie, la règle de zone le suit."""
        article = self.env["product.product"].create({"name": "Farine sur le tard"})
        article.write({"is_storable": True, "wms_zone_category_id": self.ambient.id})
        self.assertTrue(article.is_storable)
        with self.assertRaises((ValidationError, UserError)):
            with self.env.cr.savepoint():
                move = self.env["stock.move"].create(
                    {
                        "product_id": article.id,
                        "uom_id": article.uom_id.id,
                        "product_uom_qty": 5,
                        "location_id": self.supplier.id,
                        "location_dest_id": self.chamber.id,
                    }
                )
                move._action_confirm()
                move.quantity = 5
                move.picked = True
                move._action_done()

    def test_a_storable_article_may_still_lose_its_category(self):
        """Hors périmètre : vider la catégorie reste permis (moteur, données anciennes)."""
        article = self.env["product.product"].create(
            {"name": "Farine", "is_storable": True, "wms_zone_category_id": self.ambient.id}
        )
        article.wms_zone_category_id = False
        self.assertFalse(article.wms_zone_category_id)
