# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo.tests import tagged

from odoo.addons.base.tests.common import BaseCommon


@tagged("post_install", "-at_install")
class TestAvailabilityHeld(BaseCommon):
    """The committed stock availability counts the stock of a lot on hold (pending
    or blocked) as held, not available: available = on hand - reserved - held."""

    # The view is computed in SQL, the same for every reader: the tests set up stock,
    # lots and decisions as the superuser, as test_hold_committed_lot does.
    _test_user_groups = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stock_loc = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        ).lot_stock_id
        cls.product = cls.env["product.product"].create(
            {"name": "Yarn", "is_storable": True, "tracking": "lot"}
        )
        cls.loose = cls.env["product.product"].create(
            {"name": "Needles", "is_storable": True}
        )

    def _stocked_lot(self, name, quantity):
        lot = self.env["stock.lot"].create({"name": name, "product_id": self.product.id})
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.stock_loc, quantity, lot_id=lot
        )
        return lot

    def _row(self, product, lot=None):
        # A SQL view: what was written is flushed, then read again.
        self.env.flush_all()
        self.env.invalidate_all()
        row = self.env["qs.stock.commitment.availability"].search(
            [
                ("product_id", "=", product.id),
                ("lot_id", "=", lot.id if lot else False),
                ("location_id", "=", self.stock_loc.id),
            ]
        )
        self.assertEqual(len(row), 1)
        return row

    def _assert_row(self, row, physical, held, available):
        self.assertRecordValues(
            row,
            [
                {
                    "physical_qty": physical,
                    "committed_qty": 0,
                    "other_reserved_qty": 0,
                    "held_qty": held,
                    "available_qty": available,
                }
            ],
        )

    def test_pending_lot_is_held(self):
        free_lot = self._stocked_lot("LOT-FREE", 30)
        held_lot = self._stocked_lot("LOT-PENDING", 50)
        held_lot._qs_decide("hold", "New lot, waiting for its control")
        self.assertEqual(held_lot.qs_hold_state, "pending")
        self._assert_row(self._row(self.product, held_lot), 50, 50, 0)
        # The available lot beside it is unchanged.
        self._assert_row(self._row(self.product, free_lot), 30, 0, 30)

    def test_blocked_lot_is_held_until_released(self):
        lot = self._stocked_lot("LOT-BLOCKED", 20)
        lot._qs_decide("block", "Contamination")
        self.assertEqual(lot.qs_hold_state, "blocked")
        self._assert_row(self._row(self.product, lot), 20, 20, 0)
        lot._qs_decide("release", "Control passed")
        self.assertEqual(lot.qs_hold_state, "available")
        self._assert_row(self._row(self.product, lot), 20, 0, 20)

    def test_reserved_part_of_available_lot_is_not_held(self):
        lot = self._stocked_lot("LOT-RESERVED", 10)
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 4,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                "restrict_lot_id": lot.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.quantity, 4)
        row = self._row(self.product, lot)
        self.assertRecordValues(
            row,
            [
                {
                    "physical_qty": 10,
                    "other_reserved_qty": 4,
                    "held_qty": 0,
                    "available_qty": 6,
                }
            ],
        )

    def test_stock_without_lot_is_never_held(self):
        self.env["stock.quant"]._update_available_quantity(self.loose, self.stock_loc, 7)
        self._assert_row(self._row(self.loose), 7, 0, 7)
