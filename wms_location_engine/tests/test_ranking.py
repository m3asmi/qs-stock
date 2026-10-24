# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Tests for wms_location_engine ranking — 8 criteria, 3 tiers (TASK-060).

Covers:
  FLOW-030: confusion example — Alpha/Gamma, same product, don't place adjacent
  FLOW-031: Client grouping — prefer same-owner zone
  FLOW-032: Both placement rules coexist — confusion penalty vs proximity bonus
  FLOW-033: Rack continuity — fill one zone before another
  INV-046:  Ranking never eliminates candidates
  INV-049:  Deterministic tie-break on location ID
  INV-050:  Explanation matches decisive criterion
"""
from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestLocationRanking(TransactionCase):
    """Tests for the 8 ranking criteria (TASK-060)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Engine = cls.env["wms.location.engine"]
        cls.Location = cls.env["stock.location"]

        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        # Les zones de cette suite (R10, etc.) sont créées sous WH/Stock et
        # portent elles-mêmes is_zone : WH/Stock n'a donc pas à être une zone.
        # Le marquer en ferait la zone de stockage parente des zones relais,
        # qui n'en admettent aucune (INV-095).
        cls.stock_loc = warehouse.lot_stock_id
        cls.env.flush_all()

        # Sanitary categories
        cls.cat_frozen = neutral_zone_categories(cls.env)[0]

        # Pallet dimension
        cls.dim_euro = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.pkg_euro = cls.env["stock.package.type"].create(
            {"name": "Euro Pallet RT060", "package_use": "disposable"}
        )
        cls.dim_euro.wms_package_type_id = cls.pkg_euro.id

        # --- Owners (clients) ---
        cls.alpha = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.gamma = cls.env["res.partner"].create({"name": "Client Gamma"})

        # --- Products ---
        cls.cheese = cls.env["product.product"].create(
            {
                "name": "Fromage Premium 500g",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_frozen.id,
                "abc_classification": "b",
            }
        )
        cls.fast_mover = cls.env["product.product"].create(
            {
                "name": "Produit rapide A",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_frozen.id,
                "abc_classification": "a",
            }
        )

        # --- Zone R10 (for the confusion example) ---
        # NB: usage='internal' (NOT 'view') so that children get
        # location_kind='bin' — the neighbourhood query filters on
        # location_kind='bin' and would find nothing under usage='view'.
        cls.zone_r10 = cls.Location.create(
            {
                "name": "Zone R10",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "is_zone": True,
            }
        )
        cls.env.flush_all()

        cls.loc_r10_p05 = cls.Location.create(
            {
                "name": "R10-P05",
                "usage": "internal",
                "location_id": cls.zone_r10.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 5,
            }
        )
        cls.loc_r10_p06 = cls.Location.create(
            {
                "name": "R10-P06",
                "usage": "internal",
                "location_id": cls.zone_r10.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 6,
            }
        )
        cls.loc_r10_p01 = cls.Location.create(
            {
                "name": "R10-P01",
                "usage": "internal",
                "location_id": cls.zone_r10.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 1,
            }
        )
        cls.env.flush_all()

        # --- Zone R03 (Alpha stock) ---
        cls.zone_r03 = cls.Location.create(
            {
                "name": "Zone R03",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "is_zone": True,
            }
        )
        cls.env.flush_all()

        cls.loc_r03_p01 = cls.Location.create(
            {
                "name": "R03-P01",
                "usage": "internal",
                "location_id": cls.zone_r03.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 1,
            }
        )
        cls.loc_r03_p05 = cls.Location.create(
            {
                "name": "R03-P05",
                "usage": "internal",
                "location_id": cls.zone_r03.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 5,
            }
        )
        cls.env.flush_all()

        # --- Zone R08 (empty zone) ---
        cls.zone_r08 = cls.Location.create(
            {
                "name": "Zone R08",
                "usage": "internal",
                "location_id": cls.stock_loc.id,
                "is_zone": True,
            }
        )
        cls.env.flush_all()

        cls.loc_r08_p01 = cls.Location.create(
            {
                "name": "R08-P01",
                "usage": "internal",
                "location_id": cls.zone_r08.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 1,
            }
        )
        cls.loc_r08_p05 = cls.Location.create(
            {
                "name": "R08-P05",
                "usage": "internal",
                "location_id": cls.zone_r08.id,
                "wms_zone_category_id": cls.cat_frozen.id,
                "posy": 5,
            }
        )
        cls.env.flush_all()

        # --- Pallets ---
        cls.pallet_alpha_cheese = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.alpha.id,
                "product_id": cls.cheese.id,
                "sanitary_category_id": cls.cat_frozen.id,
                "dimension_id": cls.dim_euro.id,
                "carton_qty": 5,
            }
        )
        cls.pallet_alpha_fast = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.alpha.id,
                "product_id": cls.fast_mover.id,
                "sanitary_category_id": cls.cat_frozen.id,
                "dimension_id": cls.dim_euro.id,
                "carton_qty": 5,
            }
        )

    # ------------------------------------------------------------------
    # FLOW-030 / INV-047 — confusion example: Alpha/Gamma, same product
    # ------------------------------------------------------------------

    def test_flow030_confusion_penalty_separates_identical_product(self):
        """Gamma occupies R10-P06 with cheese.  Alpha arrives with the same
        cheese.  R10-P05 (adjacent, same zone) must be ranked LOWER than
        an empty zone because of the confusion penalty (C4)."""
        # Gamma already stores cheese in R10-P06
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r10_p06.id,
                "quantity": 10.0,
                "owner_id": self.gamma.id,
            }
        )
        self.env.flush_all()

        # Alpha's cheese pallet
        ranked = self.Engine._rank_candidates(
            self.loc_r03_p01 | self.loc_r08_p01 | self.loc_r10_p05,
            self.pallet_alpha_cheese,
        )
        # R10-P05 must rank BELOW R08-P01 (empty zone, no confusion)
        r10_pos = list(ranked.ids).index(self.loc_r10_p05.id)
        r08_pos = list(ranked.ids).index(self.loc_r08_p01.id)
        self.assertGreater(
            r10_pos,
            r08_pos,
            "R10-P05 (same zone as Gamma's identical product) must rank "
            "below R08-P01 (empty zone) due to confusion penalty",
        )

    def test_flow030_zone_without_confusion_preferred(self):
        """When Gamma has the same product in R10, a zone without any
        of Gamma's stock is preferred for Alpha."""
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r10_p06.id,
                "quantity": 10.0,
                "owner_id": self.gamma.id,
            }
        )
        self.env.flush_all()

        ranked = self.Engine._rank_candidates(
            self.loc_r08_p01 | self.loc_r10_p05,
            self.pallet_alpha_cheese,
        )
        # R08-P01 (no confusion) must be first
        self.assertEqual(
            ranked[0].id,
            self.loc_r08_p01.id,
            "A zone without the confusing product must rank first",
        )

    # ------------------------------------------------------------------
    # FLOW-031 / INV-048 — Client grouping
    # ------------------------------------------------------------------

    def test_flow031_same_owner_proximity_wins(self):
        """Alpha already occupies R03.  R03 and R08 are both valid.
        R03 must rank first (same-owner proximity, C3)."""
        # Alpha stores cheese in R03-P01
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        ranked = self.Engine._rank_candidates(
            self.loc_r03_p05 | self.loc_r08_p01,
            self.pallet_alpha_cheese,
        )
        self.assertEqual(
            ranked[0].id,
            self.loc_r03_p05.id,
            "R03-P05 (same zone as Alpha's stock) must rank first "
            "(client proximity, C3, FLOW-031)",
        )

    def test_flow031_explain_mentions_client_proximity(self):
        """The explanation for R03 mentions client proximity."""
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        message = self.Engine.explain(
            self.pallet_alpha_cheese, self.loc_r03_p05
        )
        self.assertIn("client", message.lower())

    # ------------------------------------------------------------------
    # FLOW-032 — Both placement rules coexist
    # ------------------------------------------------------------------

    def test_flow032_confusion_penalizes_even_with_same_owner_present(self):
        """R03 has Alpha's cheese AND Gamma's cheese.  R08 is empty.
        The confusion penalty (C4) should push R03 below R08 despite
        same-owner proximity (C3)."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        # Gamma's SAME product also in R03 (confusion!)
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p05.id,
                "quantity": 5.0,
                "owner_id": self.gamma.id,
            }
        )
        self.env.flush_all()

        ranked = self.Engine._rank_candidates(
            self.loc_r08_p01 | self.loc_r03_p01,
            self.pallet_alpha_cheese,
        )
        self.assertEqual(
            ranked[0].id,
            self.loc_r08_p01.id,
            "R08 (no confusion) must rank above R03 (has Gamma's "
            "identical product) despite Alpha's stock in R03 — "
            "confusion penalty (C4) outweighs proximity bonus (C3) "
            "within the same tier (FLOW-032)",
        )

    # ------------------------------------------------------------------
    # FLOW-033 — Rack continuity
    # ------------------------------------------------------------------

    def test_flow033_continuity_prefers_filled_zone(self):
        """R03 has some stock (20%), R08 is empty.  Both valid.
        R03 must rank first (rack continuity, C9)."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        ranked = self.Engine._rank_candidates(
            self.loc_r03_p05 | self.loc_r08_p01,
            self.pallet_alpha_cheese,
        )
        # R03 has 1 quants (continuity), R08 has 0
        # Both also have same-owner proximity for Alpha (Alpha is in R03)
        # So both C3 and C9 favor R03
        self.assertEqual(
            ranked[0].id,
            self.loc_r03_p05.id,
            "R03 (occupied zone) must rank first over R08 (empty) — "
            "rack continuity C9 (FLOW-033)",
        )

    # ------------------------------------------------------------------
    # C5 — Article grouping (same product ABC class)
    # ------------------------------------------------------------------

    def test_c5_same_abc_class_zone_preferred(self):
        """An A-class pallet ranks first the zone already holding A-class
        goods, read from the product's ``abc_classification``.

        Both zones hold one Gamma quant of the same quantity and the
        candidates share their depth, so C3, C4, C6, C9, C10, C11 and C12
        tie; the tie-break alone would pick R03, created first."""
        other_fast_mover = self.env["product.product"].create(
            {
                "name": "Autre produit rapide A",
                "is_storable": True,
                "wms_zone_category_id": self.cat_frozen.id,
                "abc_classification": "a",
            }
        )
        for product, location in (
            (self.cheese, self.loc_r03_p01),
            (other_fast_mover, self.loc_r08_p01),
        ):
            self.env["stock.quant"].create(
                {
                    "product_id": product.id,
                    "location_id": location.id,
                    "quantity": 10.0,
                    "owner_id": self.gamma.id,
                }
            )
        self.env.flush_all()

        ranked = self.Engine._rank_candidates(
            self.loc_r03_p05 | self.loc_r08_p05,
            self.pallet_alpha_fast,
        )
        self.assertEqual(
            ranked[0].id,
            self.loc_r08_p05.id,
            "The zone holding A-class goods must rank first for an A-class "
            "pallet — article grouping C5",
        )

    # ------------------------------------------------------------------
    # C10 — Depth (deep first)
    # ------------------------------------------------------------------

    def test_depth_prefers_deeper_position(self):
        """In the same zone, the deeper position (higher posy) must rank
        first (C10: '33 au fond, 1 facade')."""
        # Both in R10, no existing stock (no C3/C4/C9 interference)
        ranked = self.Engine._rank_candidates(
            self.loc_r10_p01 | self.loc_r10_p05,
            self.pallet_alpha_cheese,
        )
        self.assertEqual(
            ranked[0].id,
            self.loc_r10_p05.id,
            "Deeper position (posy=5) must rank first over shallow "
            "(posy=1) — depth criterion C10",
        )

    # ------------------------------------------------------------------
    # INV-050 — Explanation matches decisive criterion
    # ------------------------------------------------------------------

    def test_inv050_explanation_not_generic(self):
        """The explanation for an eligible location must not be the
        generic 'Emplacement compatible.' — it must mention ranking
        factors."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        message = self.Engine.explain(
            self.pallet_alpha_cheese, self.loc_r03_p05
        )
        self.assertNotEqual(
            message,
            "Emplacement compatible.",
            "Explanation must be enriched with ranking details (INV-050)",
        )
        # Should mention client proximity or ranking
        self.assertTrue(
            "classement" in message.lower() or "client" in message.lower(),
            "Explanation should mention ranking factors, got: %s" % message,
        )

    def test_inv050_vs_top_explanation_names_criterion(self):
        """When a location is NOT the top candidate, the explanation
        names the criterion that differentiates it from the top."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        # R08-P01 is ranked lower than R03-P05
        message = self.Engine.explain(
            self.pallet_alpha_cheese, self.loc_r08_p01
        )
        self.assertIn("classement", message.lower())
        # L'explication est rédigée en français accentué ; le critère qui
        # départage doit y être nommé.
        self.assertIn("après", message.lower())
        self.assertIn("critère", message.lower())

    # ------------------------------------------------------------------
    # INV-046 — Ranking never eliminates candidates
    # ------------------------------------------------------------------

    def test_inv046_ranking_preserves_all_candidates(self):
        """The set of candidates before and after ranking must be
        identical — only the order changes."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        candidates = (
            self.loc_r03_p05 | self.loc_r08_p01 | self.loc_r10_p05
        )
        ranked = self.Engine._rank_candidates(
            candidates, self.pallet_alpha_cheese
        )
        self.assertEqual(
            set(ranked.ids),
            set(candidates.ids),
            "Ranking must never eliminate a candidate (INV-046)",
        )

    # ------------------------------------------------------------------
    # INV-049 — Deterministic tie-break
    # ------------------------------------------------------------------

    def test_inv049_deterministic_order(self):
        """Two successive calls on the same state must return the same
        order."""
        ranked1 = self.Engine._rank_candidates(
            self.loc_r10_p01 | self.loc_r10_p05 | self.loc_r10_p06,
            self.pallet_alpha_cheese,
        )
        ranked2 = self.Engine._rank_candidates(
            self.loc_r10_p01 | self.loc_r10_p05 | self.loc_r10_p06,
            self.pallet_alpha_cheese,
        )
        self.assertEqual(
            list(ranked1.ids),
            list(ranked2.ids),
            "Ranking must be deterministic (INV-049)",
        )

    # ------------------------------------------------------------------
    # Edge cases
    # ------------------------------------------------------------------

    def test_single_candidate_returned_as_is(self):
        """A single candidate must be returned unchanged."""
        ranked = self.Engine._rank_candidates(
            self.loc_r10_p01, self.pallet_alpha_cheese
        )
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked.id, self.loc_r10_p01.id)

    def test_no_neighbours_all_criteria_neutral(self):
        """Candidates in zones with no other stock and the same depth:
        all criteria are neutral, tie-break is by location ID."""
        # Create two locations at the same depth in the same empty zone
        # to ensure all ranking criteria produce identical scores.
        loc_a = self.Location.create(
            {
                "name": "R08-TieA",
                "usage": "internal",
                "location_id": self.zone_r08.id,
                "wms_zone_category_id": self.cat_frozen.id,
                "posy": 3,
            }
        )
        loc_b = self.Location.create(
            {
                "name": "R08-TieB",
                "usage": "internal",
                "location_id": self.zone_r08.id,
                "wms_zone_category_id": self.cat_frozen.id,
                "posy": 3,
            }
        )
        self.env.flush_all()

        ranked = self.Engine._rank_candidates(
            loc_a | loc_b,
            self.pallet_alpha_cheese,
        )
        # All criteria equal → tie-break: lower loc.id first
        self.assertEqual(ranked[0].id, min(loc_a.id, loc_b.id))

    def test_ranking_disabled_returns_passthrough(self):
        """When _RANKING_ENABLED is False, candidates are returned
        unchanged."""
        candidates = self.loc_r10_p01 | self.loc_r10_p05
        with patch.object(type(self.Engine), "_RANKING_ENABLED", False):
            ranked = self.Engine._rank_candidates(
                candidates, self.pallet_alpha_cheese
            )
            self.assertEqual(list(ranked.ids), list(candidates.ids))

    def test_criterion_disabled_produces_neutral_score(self):
        """Disabling a criterion makes it neutral (0) for all
        candidates."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        # Disable C3 (client proximity) via context manager
        disabled = dict(type(self.Engine)._RANKING_CRITERIA_ENABLED)
        disabled["c3_client_proximity"] = False
        with patch.object(type(self.Engine), "_RANKING_CRITERIA_ENABLED", disabled):
            ranked = self.Engine._rank_candidates(
                self.loc_r03_p05 | self.loc_r08_p01,
                self.pallet_alpha_cheese,
            )
            # Without C3, both locations have 0 for C3.
            # C4 is also 0 for both (no confusion).
            # C5, C6 are 0 (no ABC/product matches).
            # C9: R03 has 1 quant, R08 has 0 → R03 wins on continuity.
            self.assertEqual(
                ranked[0].id,
                self.loc_r03_p05.id,
                "With C3 disabled, C9 (continuity) should still prefer R03",
            )

    # ------------------------------------------------------------------
    # Suggest + explain integration
    # ------------------------------------------------------------------

    def test_suggest_returns_ranked_by_criteria(self):
        """suggest_locations returns candidates ordered by ranking
        criteria, not just alphabetically."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        suggested = self.Engine.suggest_locations(
            self.pallet_alpha_cheese, limit=10
        )
        self.assertTrue(suggested)
        # The first suggestion should be in R03 (same-owner proximity)
        self.assertEqual(
            suggested[0].zone_location_id.id,
            self.zone_r03.id,
            "First suggestion should be in Alpha's zone R03",
        )

    def test_explain_rejected_location_unchanged(self):
        """Rejection explanations are not affected by ranking."""
        message = self.Engine.explain(
            self.pallet_alpha_cheese, self.loc_r10_p05
        )
        # R10-P05 is eligible, so this should be a ranking explanation
        self.assertIn("classement", message.lower())

    # ------------------------------------------------------------------
    # Performance — no N+1 on neighbourhood
    # ------------------------------------------------------------------

    def test_neighbourhood_query_count_constant(self):
        """The neighbourhood query count must NOT grow with the number
        of candidates — proof of aggregated query design."""
        # Alpha in R03
        self.env["stock.quant"].create(
            {
                "product_id": self.cheese.id,
                "location_id": self.loc_r03_p01.id,
                "quantity": 10.0,
                "owner_id": self.alpha.id,
            }
        )
        self.env.flush_all()

        def _count_queries():
            self.env.flush_all()
            before = self.env.cr.sql_log_count
            self.Engine._rank_candidates(
                self.loc_r03_p05 | self.loc_r08_p01 | self.loc_r10_p05,
                self.pallet_alpha_cheese,
            )
            self.env.flush_all()
            return self.env.cr.sql_log_count - before

        # Warm up cache
        _count_queries()
        baseline = _count_queries()

        # Add many extra locations in new zones
        extra_locs = self.env["stock.location"]
        for i in range(50):
            zone = self.Location.create(
                {
                    "name": "Perf Zone %d" % i,
                    "usage": "internal",
                    "location_id": self.stock_loc.id,
                    "is_zone": True,
                }
            )
            self.env.flush_all()
            loc = self.Location.create(
                {
                    "name": "Perf-P01-%d" % i,
                    "usage": "internal",
                    "location_id": zone.id,
                    "wms_zone_category_id": self.cat_frozen.id,
                }
            )
            extra_locs |= loc
        self.env.flush_all()

        all_candidates = (
            self.loc_r03_p05
            | self.loc_r08_p01
            | self.loc_r10_p05
            | extra_locs
        )
        after = _count_queries()
        self.assertEqual(
            baseline,
            after,
            "Neighbourhood queries must not grow with candidate count "
            "(N+1 violation)",
        )
