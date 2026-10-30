# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo.tests import tagged

from .common import SecondaryStockCommon


@tagged("post_install", "-at_install")
class TestMoveTotal(SecondaryStockCommon):
    def test_two_lines_total_on_the_move(self):
        """CM-12: a receipt of 500 kg entered in two lines of 20 and 20
        bobbins totals 40 bobbins on the move, before and after validation;
        the secondary demand of the OCA stays as entered."""
        receipt = self._picking(
            self.warehouse.in_type_id,
            self.supplier_location,
            self.stock_location,
            500.0,
            38.0,
        )
        move = receipt.move_ids
        self._set_lines(
            move,
            [
                {"kg": 250.0, "lot_name": "LOT-A", "secondary": 20.0},
                {"kg": 250.0, "lot_name": "LOT-A", "secondary": 20.0},
            ],
        )
        self.assertEqual(move.qs_secondary_quantity, 40.0)
        self._validate(receipt)
        self.assertEqual(move.move_line_ids.mapped("state"), ["done", "done"])
        self.assertEqual(move.qs_secondary_quantity, 40.0)
        self.assertEqual(move.quantity, 500.0)
        self.assertEqual(move.secondary_uom_qty, 38.0)

    def test_total_keeps_to_the_move_unit(self):
        """A line in cones is left out of a move in bobbins: the total never
        adds two units."""
        receipt = self._picking(
            self.warehouse.in_type_id,
            self.supplier_location,
            self.stock_location,
            300.0,
            20.0,
        )
        move = receipt.move_ids
        self._set_lines(
            move,
            [
                {"kg": 200.0, "lot_name": "LOT-C", "secondary": 20.0},
                {
                    "kg": 100.0,
                    "lot_name": "LOT-C",
                    "secondary": 7.0,
                    "unit": self.cone,
                },
            ],
        )
        self._validate(receipt)
        self.assertEqual(move.secondary_uom_id, self.bobbin)
        self.assertEqual(move.qs_secondary_quantity, 20.0)

    def test_move_without_secondary_unit(self):
        receipt = self._picking(
            self.warehouse.in_type_id,
            self.supplier_location,
            self.stock_location,
            100.0,
            0.0,
            unit=self.env["product.secondary.unit"],
        )
        move = receipt.move_ids
        self._set_lines(move, [{"kg": 100.0, "lot_name": "LOT-N", "secondary": 0.0}])
        self._validate(receipt)
        self.assertFalse(move.secondary_uom_id)
        self.assertEqual(move.qs_secondary_quantity, 0.0)

    def test_weight_and_bobbins_independent(self):
        """Changing the kilograms of a line, done or not, leaves the total;
        changing its bobbins changes it."""
        receipt = self._picking(
            self.warehouse.in_type_id,
            self.supplier_location,
            self.stock_location,
            500.0,
            40.0,
        )
        move = receipt.move_ids
        line = self._set_lines(
            move, [{"kg": 500.0, "lot_name": "LOT-W", "secondary": 40.0}]
        )
        line.quantity = 480.0
        self.assertEqual(move.qs_secondary_quantity, 40.0)
        self._validate(receipt)
        line.quantity = 498.0
        self.assertEqual(move.qs_secondary_quantity, 40.0)
        self.assertEqual(move.quantity, 498.0)
        line.secondary_uom_qty = 39.0
        self.assertEqual(move.qs_secondary_quantity, 39.0)
        self.assertEqual(line.quantity, 498.0)

    def test_column_in_the_picking_operations(self):
        """The total shows in the operations of a picking, before the
        quantity, as the OCA columns: for the units of measure group."""
        arch = self.env.ref("stock.view_picking_form")._get_combined_arch()
        columns = [
            field.get("name")
            for field in arch.xpath("//field[@name='move_ids']/list/field")
        ]
        index = columns.index("qs_secondary_quantity")
        self.assertEqual(columns[index + 1], "quantity")
        column = arch.xpath(
            "//field[@name='move_ids']/list/field[@name='qs_secondary_quantity']"
        )[0]
        self.assertEqual(column.get("groups"), "uom.group_uom")
