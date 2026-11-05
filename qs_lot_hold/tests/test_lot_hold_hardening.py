# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestLotHoldHardening(BaseCommon):
    """Quantity typed without a lot, held lot in a package of a third party,
    open receipt of a lot being blocked."""

    # Odoo 20.0's BaseCommon runs each test as a user holding only
    # base.group_user: the scenarios run as the administrator, the rights
    # only through with_user().
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        cls.quarantine_loc = cls.env["stock.location"].create(
            {"name": "Quarantine", "location_id": cls.warehouse.view_location_id.id}
        )
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.product = cls.env["product.product"].create(
            {"name": "Board", "is_storable": True, "tracking": "lot"}
        )
        cls.controller = new_test_user(
            cls.env, login="qs_lot_hard_controller", groups="qs_lot_hold.group_lot_hold"
        )

    # helpers

    def _lot(self, name):
        return self.env["stock.lot"].create({"name": name, "product_id": self.product.id})

    def _stock(self, lot, quantity, package=None, owner=None):
        self.env["stock.quant"]._update_available_quantity(
            self.product,
            self.stock_loc,
            quantity,
            lot_id=lot,
            package_id=package,
            owner_id=owner,
        )

    def _quants(self, lot, location):
        return self.env["stock.quant"].search(
            [("lot_id", "=", lot.id), ("location_id", "=", location.id)]
        )

    def _decide(self, lot, decision_type):
        self.env["qs.stock.lot.hold.decide"].with_user(self.controller).create(
            {"lot_id": lot.id, "decision_type": decision_type, "reason": "Quality check"}
        ).action_confirm()

    def _operation(self, lot, quantity):
        self.env["qs.stock.lot.hold.operation"].with_user(self.controller).create(
            {
                "lot_id": lot.id,
                "purpose": "quarantine",
                "quantity": quantity,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.quarantine_loc.id,
            }
        ).action_confirm()

    def _picking(self, picking_type, source, destination, quantity):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "uom_id": self.product.uom_id.id,
                            "product_uom_qty": quantity,
                            "location_id": source.id,
                            "location_dest_id": destination.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        return picking

    # 1. a quantity typed without a lot takes a free lot, never a held one

    def test_typed_quantity_skips_held_lot(self):
        # The held lot is the oldest: FIFO would pick it first.
        held = self._lot("HELD")
        free = self._lot("FREE")
        self._stock(held, 10)
        self._stock(free, 10)
        self._decide(held, "hold")
        delivery = self._picking(
            self.warehouse.out_type_id, self.stock_loc, self.customer_loc, 5
        )
        move = delivery.move_ids
        move._do_unreserve()
        self.assertFalse(move.move_line_ids)
        move.quantity = 5
        self.assertRecordValues(move.move_line_ids, [{"lot_id": free.id, "quantity": 5}])
        # A held lot chosen by hand stays refused.
        with self.assertRaises(UserError):
            move.move_line_ids.lot_id = held
        move.picked = True
        delivery.button_validate()
        self.assertEqual(delivery.state, "done")
        self.assertEqual(sum(self._quants(held, self.stock_loc).mapped("quantity")), 10)
        self.assertEqual(sum(self._quants(free, self.stock_loc).mapped("quantity")), 5)

    # 2. the dedicated operation takes a held lot in a package of a third party

    def test_operation_keeps_package_and_owner(self):
        lot = self._lot("CONSIGNED")
        package = self.env["stock.package"].create({"name": "PK-CONSIGNED"})
        owner = self.env["res.partner"].create({"name": "Consignor"})
        self._stock(lot, 6, package=package, owner=owner)
        self._decide(lot, "block")
        # Part of the package: the quantity leaves it, its owner stays.
        self._operation(lot, 2)
        # The rest: the whole package goes along.
        self._operation(lot, 4)
        moves = self.env["stock.move"].search([("origin", "=", lot.name)], order="id")
        self.assertEqual(moves.mapped("state"), ["done", "done"])
        self.assertRecordValues(
            moves.move_line_ids.sorted("id"),
            [
                {
                    "quantity": 2,
                    "package_id": package.id,
                    "result_package_id": False,
                    "owner_id": owner.id,
                },
                {
                    "quantity": 4,
                    "package_id": package.id,
                    "result_package_id": package.id,
                    "owner_id": owner.id,
                },
            ],
        )
        self.assertFalse(
            self._quants(lot, self.stock_loc).filtered(lambda q: q.quantity),
            "Nothing of the lot is left, nor negative, in the source location.",
        )
        self.assertRecordValues(
            self._quants(lot, self.quarantine_loc).sorted("quantity"),
            [
                {"quantity": 2, "package_id": False, "owner_id": owner.id},
                {"quantity": 4, "package_id": package.id, "owner_id": owner.id},
            ],
        )
        self.assertEqual(package.location_id, self.quarantine_loc)
        self.assertEqual(lot.qs_hold_state, "blocked")
        with self.assertRaisesRegex(UserError, "are available in"):
            self._operation(lot, 1)
        self.assertEqual(self.env["stock.move"].search_count([("origin", "=", lot.name)]), 2)

    # 3. blocking a lot keeps its open receipt, not its delivery nor transfer

    def test_block_keeps_receipt_lines_only(self):
        lot = self._lot("INBOUND")
        self._stock(lot, 5)
        receipt = self._picking(
            self.warehouse.in_type_id, self.supplier_loc, self.stock_loc, 3
        )
        receipt.move_ids.move_line_ids.write({"lot_id": lot.id, "quantity": 3})
        delivery = self._picking(
            self.warehouse.out_type_id, self.stock_loc, self.customer_loc, 2
        )
        transfer = self._picking(
            self.warehouse.int_type_id, self.stock_loc, self.quarantine_loc, 2
        )
        (delivery | transfer).action_assign()
        self.assertEqual((delivery | transfer).move_ids.move_line_ids.lot_id, lot)
        self._decide(lot, "block")
        self.assertRecordValues(
            receipt.move_ids.move_line_ids, [{"lot_id": lot.id, "quantity": 3}]
        )
        self.assertFalse((delivery | transfer).move_ids.move_line_ids)
        receipt.move_ids.picked = True
        receipt.button_validate()
        self.assertEqual(receipt.state, "done")
        self.assertEqual(lot.qs_hold_state, "blocked")
        self.assertEqual(sum(self._quants(lot, self.stock_loc).mapped("quantity")), 8)
        self.assertEqual(
            sum(self._quants(lot, self.stock_loc).mapped("available_quantity")), 0
        )
        (delivery | transfer).action_assign()
        self.assertFalse((delivery | transfer).move_ids.move_line_ids)
