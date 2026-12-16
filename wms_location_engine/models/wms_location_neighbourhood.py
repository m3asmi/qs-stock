# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Pre-computed aggregated neighbourhood data for ranking (TASK-060).

Single query per data type (NOT one per candidate) — the performance
invariant imposed by the design.  Results live in Python memory for the
duration of the ``_rank_candidates`` call.
"""
from collections import defaultdict


class WmsNeighbourhood:
    """Aggregated neighbourhood data for all candidate locations.

    The neighbourhood is defined as all bins sharing the same
    ``zone_location_id`` (the chamber / cold-room).  This matches the
    confusion-rule reasoning (R10-P05 / R10-P06 in the same rack R10).
    """

    def __init__(self, env, candidates, pallet):
        """Build neighbourhood data for *candidates* relative to *pallet*.

        Executes exactly 2 SQL queries (bins + quants) regardless of the
        number of candidates — never one per candidate.
        """
        self._data = {}

        if not candidates:
            return

        pallet_owner = pallet.owner_id
        pallet_product = pallet.product_id
        product_abc = (
            pallet_product.abc_classification if pallet_product else False
        )

        # --- Aggregated query #1: bins in the same zones ---
        zones = candidates.mapped("zone_location_id")
        if not zones:
            for loc in candidates:
                self._data[loc.id] = self._empty()
            return

        # F6: No sudo() — stock.location respects ir.rule.
        neighbour_locs = env["stock.location"].search(
            [
                ("zone_location_id", "in", zones.ids),
                ("location_kind", "=", "bin"),
            ]
        )

        # --- Aggregated query #2: all quants in those bins ---
        quants = env["stock.quant"].search(
            [
                ("location_id", "in", neighbour_locs.ids),
                ("quantity", ">", 0),
            ]
        )

        # --- Lookup maps ---
        loc_zone = {
            loc.id: loc.zone_location_id.id for loc in neighbour_locs
        }
        quants_by_zone = defaultdict(list)
        for q in quants:
            zid = loc_zone.get(q.location_id.id)
            if zid:
                quants_by_zone[zid].append(q)

        # --- Per-candidate computation ---
        for loc in candidates:
            zid = loc.zone_location_id.id if loc.zone_location_id else False
            zq = quants_by_zone.get(zid, []) if zid else []

            # C3 — same-owner quants in zone (client proximity)
            same_owner = sum(1 for q in zq if q.owner_id == pallet_owner)

            # C4 — confusion: same product, DIFFERENT owner
            confusion = sum(
                1
                for q in zq
                if q.product_id == pallet_product
                and q.owner_id != pallet_owner
            )

            # C5 — same ABC classification in zone (article grouping)
            same_abc = 0
            if product_abc:
                same_abc = sum(
                    1
                    for q in zq
                    if q.product_id.abc_classification == product_abc
                )

            # C6 — same-product lots (FEFO grouping)
            same_product = sum(
                1 for q in zq if q.product_id == pallet_product
            )

            # C9 — rack continuity (total quants in zone)
            zone_fill = len(zq)

            # C10 — depth coordinate (posy)
            depth = loc.posy or 0

            # C11 — ABC-adjusted depth
            abc_depth = self._abc_depth(product_abc, depth)

            # C12 — anti-fragmentation (total quantity in zone)
            zone_qty = sum(q.quantity for q in zq)

            self._data[loc.id] = {
                "same_owner_count": same_owner,
                "confusion_count": confusion,
                "same_abc_count": same_abc,
                "same_product_count": same_product,
                "zone_fill_count": zone_fill,
                "depth": depth,
                "abc_depth_score": abc_depth,
                "anti_fragmentation": zone_qty,
            }

    def get(self, loc_id):
        """Return criterion values for *loc_id*, or zero defaults."""
        return self._data.get(loc_id, self._empty())

    @staticmethod
    def _empty():
        return {
            "same_owner_count": 0,
            "confusion_count": 0,
            "same_abc_count": 0,
            "same_product_count": 0,
            "zone_fill_count": 0,
            "depth": 0,
            "abc_depth_score": 0,
            "anti_fragmentation": 0,
        }

    @staticmethod
    def _abc_depth(product_abc, depth):
        """C11 — ABC-adjusted depth score (lower = better in sort key).

        * A → prefer shallow (near dock): positive depth (= higher = worse)
        * C → prefer deep: negated depth (= higher depth = better)
        * B → neutral: 0
        """
        if product_abc == "a":
            return depth
        if product_abc == "c":
            return -depth
        return 0
