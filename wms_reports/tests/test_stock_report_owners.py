# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Inventaire > Analyse > Stock compte le stock des clients (recette 20.0 d'un client 3PL).

stock_owner_restriction ne compte par défaut que le stock sans propriétaire :
chez un 3PL, le rapport affichait 0 pour des palettes clientes en stock.
"""
from odoo.tests import tagged
from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install", "wms_reports")
class TestStockReportOwners(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Rapport Stock", "is_company": True}
        )
        # wms_onssa_ma impose une catégorie sanitaire à toute marchandise stockable.
        categorie = cls.env["wms.zone.category"].create(
            {"name": "Catégorie Rapport Stock", "code": "RAPPORT_STOCK_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article Rapport Stock",
                "is_storable": True,
                "wms_zone_category_id": categorie.id,
            }
        )
        stock = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        ).lot_stock_id
        cls.env["stock.quant"]._update_available_quantity(
            cls.product, stock, 32, owner_id=cls.owner
        )

    def test_stock_report_counts_client_owned_stock(self):
        action = self.env.ref("stock.action_product_stock_view")
        context = safe_eval(action.context or "{}")
        product = self.product.with_context(**context)
        self.assertEqual(product.qty_available, 32)
        self.assertEqual(product.free_qty, 32)

    def test_available_products_filter_finds_client_owned_stock(self):
        """Le filtre « Produits disponibles » du rapport cherche par qty_available."""
        action = self.env.ref("stock.action_product_stock_view")
        context = safe_eval(action.context or "{}")
        found = (
            self.env["product.product"]
            .with_context(**context)
            .search([("id", "=", self.product.id), ("qty_available", ">", 0)])
        )
        self.assertEqual(found, self.product)

    def test_owner_restriction_still_applies_elsewhere(self):
        """Hors du rapport, la règle de l'OCA reste : stock propre seulement."""
        self.assertEqual(self.product.qty_available, 0)
