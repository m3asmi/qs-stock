# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.tests import TransactionCase, new_test_user

STOCK_USER = "stock.group_stock_user"
VALIDATOR = "qs_stock_inventory_variance.group_inventory_variance_validator"


class InventoryVarianceCommon(TransactionCase):
    """A shelf holding 100 units of three products at average cost, users who count
    and validate, and a variance reason."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.write(
            {"qs_inventory_recount_threshold": 5.0, "stock_inventory_auto_complete": False}
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.shelf = cls.env["stock.location"].create(
            {
                "name": "Variance shelf",
                "usage": "internal",
                "location_id": cls.warehouse.lot_stock_id.id,
            }
        )
        cls.category = cls.env["product.category"].create(
            {
                "name": "Average cost goods",
                "property_cost_method": "average",
                "property_valuation": "periodic",
            }
        )
        cls.products = cls.env["product.product"].create(
            [
                {
                    "name": f"Counted product {index}",
                    "type": "consu",
                    "is_storable": True,
                    "categ_id": cls.category.id,
                }
                for index in (1, 2, 3)
            ]
        )
        for product in cls.products:
            cls.env["stock.quant"]._update_available_quantity(product, cls.shelf, 100)
        users = {
            "counter": f"{STOCK_USER},{VALIDATOR}",
            "recounter": STOCK_USER,
            "storekeeper": STOCK_USER,
            "manager": "stock.group_stock_manager",
            "validator": VALIDATOR,
            "second_validator": VALIDATOR,
        }
        for login, groups in users.items():
            setattr(
                cls,
                login,
                new_test_user(
                    cls.env,
                    login=f"qs_{login}",
                    groups=groups,
                    company_id=cls.company.id,
                    company_ids=[Command.set(cls.company.ids)],
                ),
            )
        cls.reason = cls.env["qs.stock.variance.reason"].create({"name": "Counting error"})

    def _campaign(self, products=None):
        campaign = self.env["stock.inventory"].create(
            {
                "name": "Variance campaign",
                "product_selection": "manual",
                "location_ids": [Command.set(self.shelf.ids)],
                "product_ids": [Command.set((products or self.products).ids)],
            }
        )
        campaign.action_state_to_in_progress()
        return campaign

    def _lines(self, campaign):
        return campaign.stock_quant_ids.sorted(lambda quant: quant.product_id.id)

    def _count(self, quants, quantity, user):
        quants.with_user(user).with_context(inventory_mode=True).write(
            {"inventory_quantity": quantity}
        )

    def _apply(self, quants, user):
        return (
            quants.with_user(user).with_context(inventory_mode=True).action_apply_inventory()
        )

    def _receive(self, product, quantity, value, location=None):
        """Receive ``quantity`` of ``product`` valued ``value`` in all."""
        move = self.env["stock.move"].create(
            {
                "product_id": product.id,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": (location or self.shelf).id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": quantity,
                "value_manual": value,
            }
        )
        move._action_confirm()
        move._action_assign()
        move.picked = True
        move._action_done()
        return move
