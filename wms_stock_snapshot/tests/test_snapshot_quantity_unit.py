# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The stock-at-a-date of a snapshot equals the real stock.

The monthly snapshot is billing evidence and feeds the stock-by-client report
(``_compute_qty_at_date``): its quantity must be the quantity the quants hold,
in the article's unit, whatever unit an operation was keyed in, and a fully
consumed position must not leave a line behind.
"""
import random

from odoo import fields
from odoo.tests.common import TransactionCase, tagged

from .test_wms_stock_snapshot import SnapshotFixtureMixin


@tagged("at_install", "-post_install")
class TestSnapshotQuantityUnit(SnapshotFixtureMixin, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.customer = cls.env.ref("stock.stock_location_customers")
        cls.storable = cls.env["product.product"].create(
            {
                "name": "Article à l'unité",
                "is_storable": True,
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_category(cls.env),
            }
        )
        cls.weighed = cls.env["product.product"].create(
            {
                "name": "Article au poids",
                "is_storable": True,
                "uom_id": cls.env.ref("uom.product_uom_kgm").id,
                **_category(cls.env),
            }
        )

    def _done_move(self, product, qty, uom, src, dst):
        move = self.env["stock.move"].create(
            {
                "product_id": product.id,
                "uom_id": uom.id,
                "product_uom_qty": qty,
                "location_id": src.id,
                "location_dest_id": dst.id,
                "restrict_partner_id": self.owner.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        if not move.move_line_ids:
            move.move_line_ids = [
                (0, 0, {
                    "product_id": product.id,
                    "uom_id": uom.id,
                    "quantity": qty,
                    "location_id": src.id,
                    "location_dest_id": dst.id,
                    "owner_id": self.owner.id,
                })
            ]
        move.move_line_ids.write({"quantity": qty, "owner_id": self.owner.id, "picked": True})
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")
        return move

    def _snapshot_qty(self, product):
        qty_map = self.Snapshot._compute_qty_at_date(fields.Date.today())
        return {
            key: qty for key, qty in qty_map.items() if key[2] == product.id
        }

    def _quant_qty(self, product):
        quants = self.env["stock.quant"].search(
            [
                ("product_id", "=", product.id),
                ("location_id", "=", self.location.id),
                ("owner_id", "=", self.owner.id),
            ]
        )
        return sum(quants.mapped("quantity"))

    def test_snapshot_counts_in_product_unit(self):
        """A reception keyed in dozens: 2 dozens are 24 units in stock and in the snapshot."""
        dozen = self.env.ref("uom.product_uom_dozen")
        self._done_move(self.storable, 2, dozen, self.supplier, self.location)
        self.assertEqual(self._quant_qty(self.storable), 24)
        self.assertEqual(
            sum(self._snapshot_qty(self.storable).values()),
            24,
            "the snapshot counts the keyed quantity, not the stock",
        )

    def test_snapshot_emptied_position_leaves_no_line(self):
        """Fuzz (fixed seed): fractional kg in then all out: stock is 0, no snapshot line."""
        rng = random.Random(20261021)
        kgm = self.env.ref("uom.product_uom_kgm")
        weights = [0.1, 0.2] + [round(rng.uniform(0.1, 9.9), 2) for _i in range(6)]
        for weight in weights:
            self._done_move(self.weighed, weight, kgm, self.supplier, self.location)
        total = self._quant_qty(self.weighed)
        self._done_move(self.weighed, total, kgm, self.location, self.customer)
        self.assertFalse(
            self.weighed.uom_id.compare(self._quant_qty(self.weighed), 0),
            "fixture: the position is empty",
        )
        lines = self._snapshot_qty(self.weighed)
        self.assertFalse(
            lines, "an emptied position leaves a snapshot line: %r" % lines
        )

    def test_snapshot_tenths_in_then_out_leave_no_line(self):
        """0.1 kg + 0.2 kg in, 0.3 kg out: the position is empty."""
        kgm = self.env.ref("uom.product_uom_kgm")
        self._done_move(self.weighed, 0.1, kgm, self.supplier, self.location)
        self._done_move(self.weighed, 0.2, kgm, self.supplier, self.location)
        self._done_move(self.weighed, 0.3, kgm, self.location, self.customer)
        self.assertFalse(self.weighed.uom_id.compare(self._quant_qty(self.weighed), 0))
        lines = self._snapshot_qty(self.weighed)
        self.assertFalse(lines, "an emptied position leaves a snapshot line: %r" % lines)


def _category(env):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}
