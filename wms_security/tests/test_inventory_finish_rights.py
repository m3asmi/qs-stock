# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Seul un responsable termine un ajustement d'inventaire (recette MKZ, fiche E.1)."""

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, new_test_user


class TestInventoryFinishRights(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.storekeeper = new_test_user(
            cls.env,
            login="magasinier_terminer",
            groups="stock.group_stock_user,wms_security.group_cariste",
        )
        cls.lower_levels = cls.storekeeper | cls.env["res.users"].browse(
            [
                new_test_user(
                    cls.env,
                    login=f"niveau_{level}_terminer",
                    groups=f"stock.group_stock_user,wms_security.group_{level}",
                ).id
                for level in ("chef_equipe", "coordinateur_logistique")
            ]
        )
        cls.manager = new_test_user(
            cls.env,
            login="responsable_terminer",
            groups="stock.group_stock_user,wms_security.group_responsable_logistique",
        )
        vals = {"name": "Article à terminer", "is_storable": True}
        # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
        # toute marchandise stockable.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            category = cls.env["wms.zone.category"].search([], limit=1)
            if not category:
                category = cls.env["wms.zone.category"].create(
                    {"name": "Catégorie Terminer Test", "code": "TERMINER_TEST"}
                )
            vals["wms_zone_category_id"] = category.id
        cls.product = cls.env["product.product"].create(vals)
        cls.location = cls.env["stock.location"].create(
            {
                "name": "Position à terminer",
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
        cls.adjustment = cls.env["stock.inventory"].create(
            {
                "name": "Inventaire position",
                "location_ids": [fields.Command.set(cls.location.ids)],
                "exclude_sublocation": True,
                "product_selection": "manual",
                "product_ids": [fields.Command.set(cls.product.ids)],
            }
        )
        cls.adjustment.action_state_to_in_progress()

    def _counted(self, quantity):
        quant = self.quant.with_user(self.storekeeper).with_context(inventory_mode=True)
        quant.inventory_quantity = quantity
        self.assertTrue(self.quant.inventory_quantity_set)

    def test_the_adjustment_holds_the_quant(self):
        self.assertEqual(self.adjustment.state, "in_progress")
        self.assertEqual(self.adjustment.stock_quant_ids, self.quant)
        self.assertEqual(self.quant.current_inventory_id, self.adjustment)

    def test_lower_levels_cannot_finish(self):
        self._counted(7)
        for user in self.lower_levels:
            with self.subTest(user=user.login):
                with self.assertRaisesRegex(UserError, "Only a stock manager can finish"):
                    self.adjustment.with_user(user).action_state_to_done()
                self.assertEqual(self.adjustment.state, "in_progress")
                self.assertEqual(self.quant.current_inventory_id, self.adjustment)
                self.assertEqual(self.quant.inventory_quantity, 7)

    def test_lower_levels_cannot_write_the_done_state(self):
        for user in self.lower_levels:
            with self.subTest(user=user.login):
                with self.assertRaisesRegex(UserError, "Only a stock manager can finish"):
                    self.adjustment.with_user(user).write({"state": "done"})
                self.assertEqual(self.adjustment.state, "in_progress")

    def test_lower_levels_cannot_create_a_done_adjustment(self):
        for user in self.lower_levels:
            for vals, context in (
                ({"state": "done"}, {}),
                ({}, {"default_state": "done"}),
            ):
                with self.subTest(user=user.login, context=context):
                    inventories = (
                        self.env["stock.inventory"].with_user(user).with_context(**context)
                    )
                    with self.assertRaisesRegex(
                        UserError, "Only a stock manager can finish"
                    ):
                        inventories.create({"name": "Inventaire terminé", **vals})

    def test_lower_levels_still_create_start_and_count(self):
        adjustment = (
            self.env["stock.inventory"]
            .with_user(self.storekeeper)
            .create({"name": "Inventaire du magasinier"})
        )
        self.assertEqual(adjustment.state, "draft")
        self._counted(9)
        self.assertEqual(self.quant.inventory_quantity, 9)

    def test_manager_finishes(self):
        self.adjustment.with_user(self.manager).action_state_to_done()
        self.assertEqual(self.adjustment.state, "done")
        self.assertFalse(self.quant.current_inventory_id)
