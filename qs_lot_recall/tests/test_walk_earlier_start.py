# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import random
from datetime import timedelta

from odoo.tests import tagged

from .common import LotRecallCommon, at


@tagged("post_install", "-at_install")
class TestLotRecallWalkEarlierStart(LotRecallCommon):
    """With starts, the walk follows each lot from its earliest production from
    exposed material, even when that production is met after a later one."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        view = cls.warehouse.view_location_id
        cls.room_1 = cls.env["stock.location"].create(
            {"name": "Walk Room 1", "location_id": view.id}
        )

    def test_walk_follows_a_lot_from_its_earliest_production(self):
        """CM-14 (spec inv. 6): exposed A makes B at 5:00; B makes X at 6:00; X makes Z
        at 6:45; A makes the same lot X again at 7:00. X held exposed material from 6:00
        (through B): Z, made from X at 6:45, is exposed."""
        lot_a = self._lot("WALK-A", self.flour)
        lot_b, lot_x, lot_z = (
            self._lot(name, self.bread) for name in ("WALK-B", "WALK-X", "WALK-Z")
        )
        self._receive(lot_a, 10, self.supplier_1, at(10, days=-1), self.room_1)
        self._produce([(lot_a, 1)], (lot_b, 1), at(5), self.room_1)
        self._produce([(lot_b, 1)], (lot_x, 1), at(6))
        self._produce([(lot_x, 1)], (lot_z, 1), at(6, 45))
        self._produce([(lot_a, 1)], (lot_x, 1), at(7), self.room_1)
        lots = self.room_1.with_user(self.clerk)._qs_recall_exposure(at(4), at(7, 30))[0]
        self.assertIn(lot_x, lots)
        self.assertIn(lot_z, lots, "Z, made at 6:45 from X (exposed since 6:00), is missing")
        produced = lot_a._qs_recall_walk(starts={lot_a.id: at(4)})[1]
        self.assertIn(lot_z, produced.lot_id)

    def test_walk_matches_the_closure_of_random_productions(self):
        """Spec inv. 2, 3, 6: random productions between six lots (cycles included). The
        walk returns the closure of the consumed-produced links, downstream and upstream;
        with a start, each lot is followed from its earliest production from exposed
        material."""
        rng = random.Random(9)
        failures = []
        for rnd in range(3):
            lots = [self._lot(f"WALK{rnd}-{i}", self.flour) for i in range(6)]
            for lot in lots:
                self._receive(lot, 50, self.supplier_1, at(0, days=-1))
            productions = []  # (when, consumed lines, produced line)
            for step in range(9):
                when = at(1) + timedelta(minutes=30 * step + rng.randint(0, 20))
                consumed = rng.sample(lots, rng.randint(1, 2))
                produced = rng.choice([lot for lot in lots if lot not in consumed])
                line = self._produce([(lot, 1) for lot in consumed], (produced, 1), when)
                productions.append((when, line.consume_line_ids, line))
            for lot in lots:
                linked = self._expected_downstream(lot, productions)
                found = lot._qs_recall_walk()[1]
                if set(found.ids) != linked:
                    failures.append(("down", rnd, lot.name, sorted(linked), sorted(found.ids)))
                linked = self._expected_upstream(lot, productions)
                found = lot._qs_recall_walk(upstream=True)[1]
                if set(found.ids) != linked:
                    failures.append(("up", rnd, lot.name, sorted(linked), sorted(found.ids)))
                start = rng.choice([when for when, _consumed, _produced in productions])
                linked = self._expected_from_start(lot, start, productions)
                found = lot._qs_recall_walk(starts={lot.id: start})[1]
                if set(found.ids) != linked:
                    failures.append(
                        ("start", rnd, lot.name, str(start), sorted(linked), sorted(found.ids))
                    )
        self.assertFalse(failures, failures)

    @staticmethod
    def _expected_downstream(lot, productions):
        """The produced lines of the productions that consumed `lot` or a lot made
        from it, step by step."""
        reached = {lot}
        changed = True
        while changed:
            changed = False
            for _when, consume, produce in productions:
                if set(consume.lot_id) & reached and produce.lot_id not in reached:
                    reached.add(produce.lot_id)
                    changed = True
        return {
            produce.id for _when, consume, produce in productions if set(consume.lot_id) & reached
        }

    @staticmethod
    def _expected_upstream(lot, productions):
        """The consumed lines of the productions that made `lot` or a lot it was made
        from, step by step."""
        reached = {lot}
        changed = True
        while changed:
            changed = False
            for _when, consume, produce in productions:
                if produce.lot_id in reached and not set(consume.lot_id) <= reached:
                    reached |= set(consume.lot_id)
                    changed = True
        return {
            line.id
            for _when, consume, produce in productions
            if produce.lot_id in reached
            for line in consume
        }

    @staticmethod
    def _expected_from_start(lot, start, productions):
        """The produced lines of the productions that consumed a lot from its start:
        `lot` from `start`, each lot made from it from its earliest such production."""
        starts = {lot.id: start}
        changed = True
        while changed:
            changed = False
            for when, consume, produce in productions:
                if any(item.id in starts and when >= starts[item.id] for item in consume.lot_id):
                    target = produce.lot_id.id
                    if target != lot.id and (target not in starts or when < starts[target]):
                        starts[target] = when
                        changed = True
        return {
            produce.id
            for when, consume, produce in productions
            if any(item.id in starts and when >= starts[item.id] for item in consume.lot_id)
        }
