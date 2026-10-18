# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.tests import freeze_time, tagged

from .common import LotRecallCommon, at


@tagged("post_install", "-at_install")
class TestLotRecallReviewLeftovers(LotRecallCommon):
    """Points left by the review of the dossier: the caller's context, a return of a
    delivery made before the exposure, and receipts after the last consumption."""

    def _assemble(self, lot, user=None, **context):
        lot = lot.with_user(user or self.clerk).with_context(**context)
        with freeze_time(at(12, days=1)):
            action = lot.action_qs_lot_recall_dossier()
        return self.env["qs.lot.recall.dossier"].browse(action["res_id"])

    def test_stock_quantity_ignores_the_callers_location(self):
        """A dossier opened from a screen filtered on a location or a warehouse still
        counts the lot in every warehouse of its company."""
        shelf = self.env["stock.location"].create(
            {"name": "Empty Shelf", "location_id": self.stock_loc.id}
        )
        lot = self._lot("L-CTX", self.flour)
        self._receive(lot, 10, self.supplier_1, at(6))
        for context in (
            {"location": shelf.id},
            {"search_location": shelf.id},
            {"warehouse_id": shelf.warehouse_id.id, "location": shelf.id, "strict": True},
        ):
            self.assertEqual(self._assemble(lot, **context).qty_in_stock, 10, context)

    def test_return_of_a_delivery_before_the_start_nets_nothing(self):
        """The lot went to the same address before and after its exposure started; the
        return of the first delivery does not net against the second one."""
        lot = self._lot("L-RET", self.flour)
        self._receive(lot, 20, self.supplier_1, at(6))
        first = self._deliver([(lot, 5)], self.address_1, at(8))
        self._deliver([(lot, 3)], self.address_1, at(11))
        self._return(first, [(lot, 2)], at(12))
        result = lot._qs_recall_customer_quantities(starts={lot.id: at(10)})
        self.assertEqual(result[lot, self.address_1][0], 3)
        # From the beginning, the return nets against its own delivery.
        result = lot._qs_recall_customer_quantities()
        self.assertEqual(result[lot, self.address_1][0], 6)

    def test_return_of_a_lot_left_out_of_a_delivery_kept_for_another(self):
        """One delivery move carries L1 (kept, after its start) and L2 (before its
        start): the return of L2 does not net against a later delivery of L2."""
        lot_1 = self._lot("L1", self.flour)
        lot_2 = self._lot("L2", self.flour)
        self._receive(lot_1, 10, self.supplier_1, at(6))
        self._receive(lot_2, 10, self.supplier_1, at(6))
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.stock_loc.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.address_1.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.flour.id,
                            "uom_id": self.flour.uom_id.id,
                            "product_uom_qty": 5,
                            "location_id": self.stock_loc.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        move = picking.move_ids
        move.move_line_ids.unlink()
        self.env["stock.move.line"].create(
            [
                {
                    "move_id": move.id,
                    "picking_id": picking.id,
                    "product_id": self.flour.id,
                    "uom_id": self.flour.uom_id.id,
                    "lot_id": lot.id,
                    "quantity": quantity,
                    "location_id": self.stock_loc.id,
                    "location_dest_id": self.customer_loc.id,
                }
                for lot, quantity in ((lot_1, 3), (lot_2, 2))
            ]
        )
        move.picked = True
        with freeze_time(at(8)):
            picking.button_validate()
        self._deliver([(lot_2, 4)], self.address_1, at(11))
        self._return(picking, [(lot_2, 2)], at(12))
        lots = lot_1 | lot_2
        result = lots._qs_recall_customer_quantities(starts={lot_1.id: at(7), lot_2.id: at(10)})
        self.assertEqual(result[lot_1, self.address_1][0], 3)
        self.assertEqual(result[lot_2, self.address_1][0], 4)

    def test_receipt_after_the_last_consumption_is_not_upstream(self):
        """Flour M is received from the mill, consumed into bread B, then received
        again from another supplier: only the first receipt is upstream of B."""
        flour_m = self._lot("M", self.flour)
        self._receive(flour_m, 10, self.supplier_1, at(6))
        bread_b = self._lot("B", self.bread)
        self._produce([(flour_m, 2)], (bread_b, 2), at(8))
        self._receive(flour_m, 5, self.supplier_2, at(9))
        lines = self._assemble(bread_b).line_ids.filtered(
            lambda line: line.direction == "upstream" and line.picking_id
        )
        self.assertEqual(lines.partner_id, self.supplier_1)
        self.assertEqual(lines.quantity, 10)
