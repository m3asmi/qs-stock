# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""The cost of a put-away suggestion does not grow with the stock.

Load test of 28 October 2026 on a copy of a 3PL client's database: one scan's suggestion
went from 2.6 s, warehouse empty, to 50 s with about 370 pallets in stock. The
levels holding other goods were each checked position by position before the
level rule refused them.
"""

from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestLevelSuggestionCost(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        cls.engine = cls.env["wms.location.engine"]
        category = neutral_zone_categories(cls.env)[0]
        chamber = cls.Location.create(
            {
                "name": "Chambre CO",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "CO",
                "wms_chamber_type": "storage",
                "wms_wall_position": 4,
                "wms_zone_category_id": category.id,
            }
        )
        storage_category = cls.env["stock.storage.category"].create(
            {"name": "Cost position", "allow_new_product": "mixed"}
        )
        cls.env["wms.location.generator"].create(
            {
                "chamber_id": chamber.id,
                "rack_start": 1,
                "rack_count": 4,
                "level_count": 4,
                "depth_to": 4,
                "storage_category_id": storage_category.id,
            }
        )._wms_generate()
        bins = cls.Location.search(
            [("location_id", "child_of", chamber.id), ("location_kind", "=", "bin")]
        )
        # The levels in the order the engine reads them.
        cls.levels = []
        for location in bins.sorted(lambda loc: (loc.complete_name, loc.id)):
            level = cls.Location._wms_level_of(location)
            if level not in cls.levels:
                cls.levels.append(level)
        cls.owner = cls.env["res.partner"].create({"name": "Cost owner"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Cost product",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": category.id,
            }
        )
        cls.stored_lot = cls.env["stock.lot"].create(
            {"name": "LOT-COST-STORED", "product_id": cls.product.id}
        )
        new_lot = cls.env["stock.lot"].create(
            {"name": "LOT-COST-NEW", "product_id": cls.product.id}
        )
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": category.id,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 1,
                "lot_line_ids": [(0, 0, {"lot_id": new_lot.id, "carton_qty": 1})],
            }
        )

    def _occupy(self, levels):
        """Another lot at the wall position: the level refuses the new lot."""
        for level in levels:
            self.env["stock.quant"]._update_available_quantity(
                self.product,
                level.sorted("wms_depth_position")[-1],
                1.0,
                lot_id=self.stored_lot,
                owner_id=self.owner,
            )

    def _suggest(self):
        self.env.flush_all()
        self.env.invalidate_all()
        before = self.env.cr.sql_log_count
        location = self.engine.suggest_locations(self.pallet, limit=1)
        return location, self.env.cr.sql_log_count - before

    def test_query_count_does_not_follow_the_occupied_levels(self):
        added = 6
        self._occupy(self.levels[:added])
        location, queries = self._suggest()
        first_free = self.levels[added].sorted("wms_depth_position")[-1]
        self.assertEqual(location, first_free)

        self._occupy(self.levels[added : 2 * added])
        location, more_queries = self._suggest()
        first_free = self.levels[2 * added].sorted("wms_depth_position")[-1]
        self.assertEqual(location, first_free)
        # Six more refused levels (eighteen reachable bins) cost less than one
        # query each; they cost several queries per position before.
        self.assertLess(
            more_queries - queries,
            added,
            "suggestion queries: %s with %s occupied levels, %s with %s"
            % (queries, added, more_queries, 2 * added),
        )

    def _proposal_with_reason(self, engine):
        """The proposal and its reason, counting the candidate passes."""
        engine_class = type(self.engine)
        with patch.object(
            engine_class,
            "_wms_compute_candidates",
            autospec=True,
            side_effect=engine_class._wms_compute_candidates,
        ) as compute:
            location, reason = engine.suggest_location_with_reason(self.pallet)
        return location, reason, compute.call_count

    def test_the_proposal_and_its_reason_take_one_candidate_pass(self):
        """The reason is the one ``explain`` gives for the proposal, without
        reading the warehouse a second time."""
        self._occupy(self.levels[:2])
        location, reason, passes = self._proposal_with_reason(self.engine)
        self.assertEqual(location, self.engine.suggest_locations(self.pallet, 1))
        self.assertEqual(reason, self.engine.explain(self.pallet, location))
        self.assertEqual(passes, 1)

    def test_no_proposal_takes_one_candidate_pass(self):
        """Every level stores other goods: no proposal, and its reason does
        not read the warehouse a second time."""
        self._occupy(self.levels)
        location, reason, passes = self._proposal_with_reason(self.engine)
        self.assertFalse(location)
        self.assertEqual(reason, self.engine.explain(self.pallet, location))
        self.assertEqual(passes, 1)

    def test_no_proposal_reason_stays_in_the_warehouse(self):
        """A warehouse without positions: the scan screen does not say a
        compatible location exists because another warehouse has one."""
        warehouse = self.env["stock.warehouse"].create(
            {"name": "Cost empty warehouse", "code": "CEW"}
        )
        engine = self.engine.with_context(wms_warehouse_id=warehouse.id)
        location, reason = engine.suggest_location_with_reason(self.pallet)
        self.assertFalse(location)
        self.assertEqual(
            reason, "Aucun emplacement actif disponible dans l'entrepôt."
        )

    def _no_proposal_reason(self):
        location, reason = self.engine.suggest_location_with_reason(self.pallet)
        self.assertFalse(location)
        self.assertEqual(reason, self.engine.explain(self.pallet, location))
        return reason

    def test_no_proposal_reason_names_the_level_rule(self):
        """Every level holds another lot: the level rule, not the real
        capacity, refuses the remaining locations (load test of 28 October
        2026)."""
        self._occupy(self.levels)
        reason = self._no_proposal_reason()
        self.assertIn("un seul lot par niveau", reason)
        self.assertNotIn("capacité réelle", reason)

    def test_no_proposal_reason_names_the_capacity(self):
        """The level prefilter removes nothing, the capacity refuses every
        location: the reason stays the capacity's."""
        engine_class = type(self.engine)
        with patch.object(
            engine_class, "_wms_capacity_allows", return_value=False
        ), patch.object(
            engine_class,
            "_wms_level_prefilter",
            side_effect=lambda pallet, candidates: candidates,
        ):
            reason = self._no_proposal_reason()
        self.assertIn("capacité réelle", reason)
        self.assertNotIn("un seul lot par niveau", reason)

    def test_no_proposal_reason_names_both_when_removed_positions_are_refused(self):
        """No level holds another lot, the capacity refuses every location:
        each free level keeps only its deepest position, so the prefilter
        removed the shallower ones, which the capacity refuses too. The level
        rule removed candidates: the reason is not the capacity's alone."""
        engine_class = type(self.engine)
        with patch.object(engine_class, "_wms_capacity_allows", return_value=False):
            reason = self._no_proposal_reason()
        self.assertIn("un seul lot par niveau", reason)
        self.assertIn("capacité réelle", reason)

    def test_no_proposal_reason_names_the_level_rule_when_it_refuses_all(self):
        """Every level holds another lot and the capacity refuses everything:
        the level rule removed every candidate, the reason names it."""
        self._occupy(self.levels)
        engine_class = type(self.engine)
        with patch.object(engine_class, "_wms_capacity_allows", return_value=False):
            reason = self._no_proposal_reason()
        self.assertIn("un seul lot par niveau", reason)

    def test_no_proposal_reason_names_the_level_rule_for_a_survivor(self):
        """A pallet of two lots: the full level rule refuses every level. The
        capacity admits the first level's position and refuses the others:
        the level rule alone refuses the location the capacity admits."""
        second_lot = self.env["stock.lot"].create(
            {"name": "LOT-COST-SECOND", "product_id": self.product.id}
        )
        self.pallet.write(
            {
                "carton_qty": 2,
                "lot_line_ids": [(0, 0, {"lot_id": second_lot.id, "carton_qty": 1})],
            }
        )
        first_level = self.levels[0]
        engine_class = type(self.engine)
        with patch.object(
            engine_class,
            "_wms_capacity_allows",
            side_effect=lambda pallet, location: location in first_level,
        ):
            reason = self._no_proposal_reason()
        self.assertIn("un seul lot par niveau", reason)
        self.assertNotIn("capacité réelle", reason)

    def test_no_proposal_reason_names_both_when_whole_levels_are_refused(self):
        """Some levels hold another lot, the capacity refuses every other
        position: both rules."""
        self._occupy(self.levels[:3])
        engine_class = type(self.engine)
        with patch.object(engine_class, "_wms_capacity_allows", return_value=False):
            reason = self._no_proposal_reason()
        self.assertIn("un seul lot par niveau", reason)
        self.assertIn("capacité réelle", reason)

    def test_no_proposal_reason_names_both_rules(self):
        """Each level keeps only its deepest free position, which the capacity
        refuses; the capacity admits the shallower ones the level rule removed:
        the reason names both rules."""
        deepest = max(
            position for level in self.levels for position in level.mapped("wms_depth_position")
        )
        engine_class = type(self.engine)
        with patch.object(
            engine_class,
            "_wms_capacity_allows",
            side_effect=lambda pallet, location: location.wms_depth_position != deepest,
        ):
            reason = self._no_proposal_reason()
        self.assertIn("un seul lot par niveau", reason)
        self.assertIn("capacité réelle", reason)

    def test_explain_gives_the_reason_of_the_location_asked(self):
        """``explain`` on a location other than the proposal, in the scan
        screen's flow, gives that location's own reason."""
        locations = self.engine.suggest_locations(self.pallet, limit=2)
        self.assertEqual(len(locations), 2)
        other = locations[1]
        expected_reason = self.engine.explain(self.pallet, other)
        # The context key the scan screen used to pass to ``explain``.
        for context in ({"wms_explain_proposal": True}, {}):
            self.assertEqual(
                self.engine.with_context(**context).explain(self.pallet, other),
                expected_reason,
            )
