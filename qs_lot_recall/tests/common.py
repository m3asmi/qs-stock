# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from datetime import datetime, timedelta

from odoo import Command
from odoo.tests import freeze_time, new_test_user

from odoo.addons.base.tests.common import BaseCommon

DAY = datetime(2026, 10, 1)


def at(hour, minute=0, days=0):
    """A datetime (UTC) of the day of the scenarios."""
    return DAY + timedelta(days=days, hours=hour, minutes=minute)


class LotRecallCommon(BaseCommon):
    """Without mrp nothing fills the consumed-produced links of stock: a production
    is two done moves (materials to the production location, the produced lot from
    it) whose lines the helper links as mrp does."""

    # Odoo 20.0's BaseCommon runs each test as a user holding only base.group_user:
    # the scenarios run as the superuser, the rights only through with_user().
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_a.id)], limit=1
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        Partner = cls.env["res.partner"]
        cls.supplier_1 = Partner.create({"name": "Flour Mill"})
        cls.supplier_2 = Partner.create({"name": "Box Maker"})
        cls.customer_1 = Partner.create({"name": "Grocer One"})
        cls.address_1 = Partner.create(
            {"name": "Grocer One Depot", "parent_id": cls.customer_1.id, "type": "delivery"}
        )
        cls.customer_2 = Partner.create({"name": "Grocer Two"})
        cls.flour = cls._product("Flour")
        cls.box = cls._product("Box")
        cls.bread = cls._product("Bread")
        cls.production_loc = cls.bread.property_stock_production
        cls.clerk = new_test_user(
            cls.env, login="qs_recall_clerk", groups="stock.group_stock_user"
        )
        cls.stock_manager = new_test_user(
            cls.env, login="qs_recall_stock_manager", groups="stock.group_stock_manager"
        )
        cls.controller = new_test_user(
            cls.env, login="qs_recall_controller", groups="qs_lot_hold.group_lot_hold"
        )

    # helpers

    @classmethod
    def _product(cls, name, **vals):
        return cls.env["product.product"].create(
            {"name": name, "is_storable": True, "tracking": "lot", **vals}
        )

    @classmethod
    def _lot(cls, name, product, **vals):
        return cls.env["stock.lot"].create({"name": name, "product_id": product.id, **vals})

    @classmethod
    def _transfer(cls, picking_type, source, dest, quantities, partner=None, when=None, env=None):
        """A transfer of `quantities` [(lot, quantity)], validated at `when`."""
        env = env or cls.env
        picking = env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": dest.id,
                "partner_id": partner.id if partner else False,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": lot.product_id.id,
                            "uom_id": lot.product_id.uom_id.id,
                            "product_uom_qty": quantity,
                            "location_id": source.id,
                            "location_dest_id": dest.id,
                        }
                    )
                    for lot, quantity in quantities
                ],
            }
        )
        return cls._validate(picking, quantities, when)

    @classmethod
    def _validate(cls, picking, quantities, when=None):
        """Validate `picking` with one line per (lot, quantity) of its moves, in order."""
        picking.action_confirm()
        picking.move_ids.move_line_ids.unlink()
        picking.env["stock.move.line"].create(
            [
                {
                    "move_id": move.id,
                    "picking_id": picking.id,
                    "product_id": move.product_id.id,
                    "uom_id": move.uom_id.id,
                    "lot_id": lot.id,
                    "quantity": quantity,
                    "location_id": move.location_id.id,
                    "location_dest_id": move.location_dest_id.id,
                }
                for move, (lot, quantity) in zip(picking.move_ids, quantities, strict=True)
            ]
        )
        picking.move_ids.picked = True
        with freeze_time(when or DAY):
            picking.button_validate()
        return picking

    @classmethod
    def _receive(cls, lot, quantity, supplier, when=None, dest=None, env=None):
        warehouse = cls.warehouse
        if env:
            warehouse = env["stock.warehouse"].search(
                [("company_id", "=", env.company.id)], limit=1
            )
        return cls._transfer(
            warehouse.in_type_id,
            cls.supplier_loc,
            dest or warehouse.lot_stock_id,
            [(lot, quantity)],
            supplier,
            when,
            env,
        )

    @classmethod
    def _deliver(cls, quantities, address, when=None, source=None):
        return cls._transfer(
            cls.warehouse.out_type_id,
            source or cls.stock_loc,
            cls.customer_loc,
            quantities,
            address,
            when,
        )

    @classmethod
    def _return(cls, picking, quantities, when=None, partner=None):
        """The native return of `picking` for `quantities` [(lot, quantity)], on the
        partner of `picking` unless `partner` is given (an empty one for none)."""
        returned = picking._create_return()
        if partner is not None:
            returned.partner_id = partner
        for move, (_lot, quantity) in zip(returned.move_ids, quantities, strict=True):
            move.product_uom_qty = quantity
        return cls._validate(returned, quantities, when)

    @classmethod
    def _done_move(cls, lot, quantity, source, dest):
        move = cls.env["stock.move"].create(
            {
                "product_id": lot.product_id.id,
                "uom_id": lot.product_id.uom_id.id,
                "product_uom_qty": quantity,
                "location_id": source.id,
                "location_dest_id": dest.id,
            }
        )
        move._action_confirm()
        move.move_line_ids.unlink()
        cls.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "product_id": move.product_id.id,
                "uom_id": move.uom_id.id,
                "lot_id": lot.id,
                "quantity": quantity,
                "location_id": source.id,
                "location_dest_id": dest.id,
            }
        )
        move.picked = True
        move._action_done()
        return move.move_line_ids

    @classmethod
    def _produce(cls, consumed, produced, when=None, source=None):
        """A production without mrp: `consumed` [(lot, quantity)] taken from `source`,
        `produced` (lot, quantity) put in stock, the lines linked as mrp does
        (mrp_production.py: finished lines' consume_line_ids = the consumed lines)."""
        with freeze_time(when or DAY):
            consume_lines = cls.env["stock.move.line"]
            for lot, quantity in consumed:
                consume_lines |= cls._done_move(
                    lot, quantity, source or cls.stock_loc, cls.production_loc
                )
            lot, quantity = produced
            produce_line = cls._done_move(lot, quantity, cls.production_loc, cls.stock_loc)
        produce_line.consume_line_ids = [Command.set(consume_lines.ids)]
        return produce_line
