"""Le magasinier compte, un responsable applique (décision du 9 octobre 2026)."""

from odoo.exceptions import UserError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user


class TestInventoryApplyRights(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.storekeeper = new_test_user(
            cls.env,
            login="magasinier_inventaire",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )
        cls.manager = new_test_user(
            cls.env,
            login="responsable_inventaire",
            groups="stock.group_stock_user,wms_security.group_responsable_logistique",
        )
        vals = {"name": "Article inventaire", "is_storable": True}
        # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
        # toute marchandise stockable.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category = cls.env["wms.zone.category"].search([], limit=1)
            if not category:
                category = cls.env["wms.zone.category"].create(
                    {"name": "Catégorie Inventaire Test", "code": "INVENTAIRE_TEST"}
                )
            vals["wms_zone_category_id"] = category.id
        cls.product = cls.env["product.product"].create(vals)
        cls.location = cls.env["stock.location"].create(
            {
                "name": "Position inventaire",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
            }
        )
        cls.env["stock.quant"]._update_available_quantity(
            cls.product, cls.location, 10
        )
        cls.quant = cls.env["stock.quant"].search(
            [("product_id", "=", cls.product.id), ("location_id", "=", cls.location.id)]
        )

    def _counted_by(self, user, quantity=7):
        quant = self.quant.with_user(user).with_context(inventory_mode=True)
        quant.inventory_quantity = quantity
        return quant

    def _moves(self):
        return self.env["stock.move"].search([("product_id", "=", self.product.id)])

    def test_storekeeper_counts_but_cannot_apply(self):
        quant = self._counted_by(self.storekeeper)
        self.assertEqual(self.quant.inventory_quantity, 7)
        with self.assertRaisesRegex(UserError, "Only a stock manager"):
            quant.action_apply_inventory()
        self.assertEqual(self.quant.quantity, 10)
        self.assertFalse(self._moves())

    def test_storekeeper_cannot_apply_from_the_header_wizard(self):
        self._counted_by(self.storekeeper)
        wizard = Form(
            self.env["stock.inventory.adjustment.name"]
            .with_user(self.storekeeper)
            .with_context(default_quant_ids=self.quant.ids)
        ).save()
        with self.assertRaisesRegex(UserError, "Only a stock manager"):
            wizard.action_apply()
        self.assertEqual(self.quant.quantity, 10)

    def test_manager_applies(self):
        self._counted_by(self.storekeeper)
        self.quant.with_user(self.manager).action_apply_inventory()
        self.assertEqual(self.quant.quantity, 7)
        self.assertTrue(self._moves())

    def test_superuser_applies(self):
        self._counted_by(self.storekeeper, quantity=4)
        self.quant.action_apply_inventory()
        self.assertEqual(self.quant.quantity, 4)
