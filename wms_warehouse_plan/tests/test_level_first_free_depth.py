# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""The operator scans a level label; Odoo picks the depth position.

A level is the set of bins of one rack sharing one ``level``. Its lane is
reached from the corridor (P01) only: the chosen bin is the deepest free one
that every shallower bin leaves reachable. A level holds one owner, product and
lot (decision of 15 October 2026).
"""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestLevelFirstFreeDepth(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        cls.Quant = cls.env["stock.quant"]
        category = neutral_zone_categories(cls.env)[0]
        cls.chamber = cls.Location.create(
            {
                "name": "Chambre LV",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "LV",
                "wms_chamber_type": "storage",
                "wms_wall_position": 4,
                "wms_zone_category_id": category.id,
            }
        )
        storage_category = cls.env["stock.storage.category"].create(
            {"name": "Level scan position", "allow_new_product": "mixed"}
        )
        # Two levels of four depths: the second proves a level is never mixed
        # with its neighbour.
        cls.env["wms.location.generator"].create(
            {
                "chamber_id": cls.chamber.id,
                "rack_start": 1,
                "rack_count": 1,
                "level_count": 2,
                "depth_to": 4,
                "storage_category_id": storage_category.id,
            }
        )._wms_generate()
        cls.level = cls.Location._wms_level_bins("LV-R01-E1")
        cls.p01, cls.p02, cls.p03, cls.p04 = cls.level.sorted("wms_depth_position")
        cls.owner = cls.env["res.partner"].create({"name": "Level owner"})
        cls.other_owner = cls.env["res.partner"].create({"name": "Other owner"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Level product",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": category.id,
            }
        )
        cls.other_product = cls.env["product.product"].create(
            {
                "name": "Other level product",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-LEVEL-A", "product_id": cls.product.id}
        )
        cls.other_lot = cls.env["stock.lot"].create(
            {"name": "LOT-LEVEL-B", "product_id": cls.product.id}
        )
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": category.id,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 1,
                "lot_line_ids": [(0, 0, {"lot_id": cls.lot.id, "carton_qty": 1})],
            }
        )

    def _store(self, location, product=None, lot=None, owner=None):
        self.Quant._update_available_quantity(
            product or self.product,
            location,
            1.0,
            lot_id=self.lot if lot is None else lot,
            owner_id=owner or self.owner,
        )

    def _choose(self, product=None, lot=None, owner=None):
        return self.Location._wms_first_free_depth(
            self.level,
            owner or self.owner,
            product or self.product,
            self.lot if lot is None else lot,
        )

    # ------------------------------------------------------------------
    # Resolution of the label
    # ------------------------------------------------------------------

    def test_label_resolves_to_the_bins_of_that_level_only(self):
        self.assertEqual(len(self.level), 4)
        self.assertEqual(
            self.level.sorted("wms_depth_position").mapped("name"),
            ["LV-R01-E1-P%02d" % depth for depth in range(1, 5)],
        )
        self.assertEqual(set(self.level.mapped("level")), {"E1"})

    def test_unknown_or_position_labels_resolve_to_nothing(self):
        for label in ("LV-R01-E9", "LV-R99-E1", "LV-R01-E1-P01", "LV-R01", "", False):
            self.assertFalse(self.Location._wms_level_bins(label), label)

    # ------------------------------------------------------------------
    # Rule 2: deepest reachable free bin
    # ------------------------------------------------------------------

    def test_empty_level_gives_the_wall_position(self):
        self.assertEqual(self._choose(), self.p04)

    def test_occupied_wall_position_gives_the_one_before(self):
        self._store(self.p04)
        self.assertEqual(self._choose(), self.p03)

    def test_bins_behind_an_occupied_bin_are_never_chosen(self):
        self._store(self.p02)
        self.assertEqual(self._choose(), self.p01)

    def test_occupied_corridor_bin_makes_the_level_full(self):
        self._store(self.p01)
        with self.assertRaises(UserError) as caught:
            self._choose()
        self.assertIn("LV-R01-E1", str(caught.exception))

    # ------------------------------------------------------------------
    # Rule 3: one owner, product and lot per level
    # ------------------------------------------------------------------

    def test_same_goods_are_accepted(self):
        self._store(self.p04)
        self._store(self.p03)
        self.assertEqual(self._choose(), self.p02)

    def test_another_lot_is_refused_naming_the_content(self):
        self._store(self.p04)
        with self.assertRaises(UserError) as caught:
            self._choose(lot=self.other_lot)
        message = str(caught.exception)
        self.assertIn("LV-R01-E1", message)
        self.assertIn(self.lot.name, message)
        self.assertIn(self.product.display_name, message)

    def test_another_product_is_refused(self):
        self._store(self.p04)
        with self.assertRaises(UserError):
            self._choose(product=self.other_product, lot=self.env["stock.lot"])

    def test_another_owner_is_refused(self):
        self._store(self.p04)
        with self.assertRaises(UserError) as caught:
            self._choose(owner=self.other_owner)
        self.assertIn(self.owner.display_name, str(caught.exception))

    def test_pending_incoming_goods_count_as_content(self):
        move = self.env["stock.move"].create(
            {
                "product_id": self.other_product.id,
                "product_uom_qty": 1.0,
                "uom_id": self.other_product.uom_id.id,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": self.p04.id,
            }
        )
        move._action_confirm()
        with self.assertRaises(UserError) as caught:
            self._choose()
        self.assertIn(self.other_product.display_name, str(caught.exception))

    def test_the_other_level_does_not_count(self):
        other_level = self.Location._wms_level_bins("LV-R01-E2")
        self._store(
            other_level.sorted("wms_depth_position")[-1],
            product=self.other_product,
            lot=self.env["stock.lot"],
        )
        self.assertEqual(self._choose(), self.p04)

    # ------------------------------------------------------------------
    # Rule 6: a neutralised bin blocks the lane
    # ------------------------------------------------------------------

    def test_neutralised_wall_position_is_never_chosen(self):
        self.p04.wms_inactive_reason = "maintenance"
        self.assertEqual(self._choose(), self.p03)

    def test_neutralised_bin_blocks_the_bins_behind_it(self):
        self.p02.wms_inactive_reason = "maintenance"
        self.assertEqual(self._choose(), self.p01)

    def test_neutralised_corridor_bin_makes_the_level_full(self):
        self.p01.wms_inactive_reason = "maintenance"
        with self.assertRaises(UserError):
            self._choose()

    # ------------------------------------------------------------------
    # The proposal follows the same rules (replay of 28 October 2026)
    # ------------------------------------------------------------------

    def _proposed_in_level(self):
        proposed = self.env["wms.location.engine"].suggest_locations(
            self.pallet, limit=20
        )
        return proposed & self.level

    def test_the_proposal_on_an_empty_level_is_the_wall_position(self):
        self.assertEqual(self._proposed_in_level(), self.p04)

    def test_no_bin_behind_an_occupied_one_is_proposed(self):
        self._store(self.p02)
        self.assertEqual(self._proposed_in_level(), self.p01)
        self.assertIn(
            "LV-R01-E1",
            self.env["wms.location.engine"].explain(self.pallet, self.p03),
        )

    def test_a_level_holding_other_goods_proposes_nothing(self):
        self._store(self.p01, product=self.other_product, lot=self.env["stock.lot"])
        self.assertFalse(self._proposed_in_level())
        self.assertIn(
            self.other_product.display_name,
            self.env["wms.location.engine"].explain(self.pallet, self.p04),
        )

    def test_a_depth_zero_bin_beside_the_level_lets_no_bin_through(self):
        # Read first, a bin outside the lane must not answer for the level.
        self.p01.copy({"name": "LV-R01-E1-P00", "wms_depth_position": 0})
        self._store(self.p02)
        self.assertEqual(self._proposed_in_level(), self.p01)

    def _two_lot_pallet(self):
        return self.pallet.copy(
            {
                "lot_line_ids": [
                    (0, 0, {"lot_id": self.lot.id, "carton_qty": 1}),
                    (0, 0, {"lot_id": self.other_lot.id, "carton_qty": 1}),
                ],
                "carton_qty": 2,
            }
        )

    def test_a_pallet_of_several_lots_is_refused_on_every_level(self):
        # Rule (i), 28 October 2026: one level, one lot, even on an empty
        # level and even when one of its lots is already there.
        self._store(self.p04)
        pallet = self._two_lot_pallet()
        engine = self.env["wms.location.engine"]
        proposed = engine.suggest_locations(pallet, limit=20)
        self.assertFalse(proposed & self.level)
        self.assertFalse(proposed & self.Location._wms_level_bins("LV-R01-E2"))
        reason = engine.explain(pallet, self.p03)
        self.assertIn(self.other_lot.name, reason)
        with self.assertRaises(UserError) as caught:
            self.Location._wms_first_free_depth(
                self.level, self.owner, self.product, self.lot, pallet=pallet
            )
        self.assertIn(pallet.name, str(caught.exception))

    def test_a_pallet_whose_other_lots_are_used_up_is_single_lot(self):
        pallet = self._two_lot_pallet()
        pallet.lot_line_ids.filtered(
            lambda line: line.lot_id == self.other_lot
        ).residual_carton_qty = 0
        self.assertEqual(
            self.Location._wms_first_free_depth(
                self.level, self.owner, self.product, self.lot, pallet=pallet
            ),
            self.p04,
        )

    def test_a_level_with_its_corridor_bin_taken_proposes_nothing(self):
        self._store(self.p01)
        self.assertFalse(self._proposed_in_level())
