# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo.exceptions import AccessError, UserError
from odoo.tests import freeze_time, tagged

from .common import LotRecallCommon, at


@tagged("post_install", "-at_install")
class TestLotRecallExposure(LotRecallCommon):
    """Cold room 1 is out of range from 4:00 to 7:30. Lots A, B, C and H (on a shelf of
    the room) were there since the day before: A leaves for cold room 2 at 5:00, C is
    delivered at 6:00, B is consumed at 7:00 into the yogurt lot FB. D left at 3:00,
    E arrives at 9:00 and G never was there."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        view = cls.warehouse.view_location_id
        Location = cls.env["stock.location"]
        cls.room_1 = Location.create({"name": "Cold Room 1", "location_id": view.id})
        cls.shelf = Location.create({"name": "Shelf", "location_id": cls.room_1.id})
        cls.room_2 = Location.create({"name": "Cold Room 2", "location_id": view.id})
        cls.milk = cls._product("Milk")
        cls.yogurt = cls._product("Yogurt")
        lots = {name: cls._lot(name, cls.milk) for name in "ABCDEGH"}
        cls.lot_fb = cls._lot("FB", cls.yogurt)
        cls.lots = lots
        for name in "ABCD":
            cls._receive(lots[name], 10, cls.supplier_1, at(10, days=-1), cls.room_1)
        cls._receive(lots["H"], 10, cls.supplier_1, at(10, days=-1), cls.shelf)
        cls._receive(lots["G"], 10, cls.supplier_1, at(10, days=-1), cls.room_2)
        internal = cls.warehouse.int_type_id
        cls._transfer(internal, cls.room_1, cls.room_2, [(lots["D"], 10)], when=at(3))
        cls._transfer(internal, cls.room_1, cls.room_2, [(lots["A"], 10)], when=at(5))
        cls._deliver([(lots["C"], 4)], cls.address_1, at(6), cls.room_1)
        cls._produce([(lots["B"], 8)], (cls.lot_fb, 6), at(7), cls.room_1)
        cls._receive(lots["E"], 10, cls.supplier_1, at(9), cls.room_1)
        cls.start, cls.end = at(4), at(7, 30)

    def test_exposed_lots_and_what_became_of_them(self):
        """CM-14: the lots present in the location during the period, moved to another
        internal location, consumed with the lots produced from them, and delivered
        with their customer and quantity; the others are left out."""
        lots, vals_list = self.room_1.with_user(self.clerk)._qs_recall_exposure(
            self.start, self.end
        )
        lot = self.lots
        self.assertEqual(lots, lot["A"] | lot["B"] | lot["C"] | lot["H"] | self.lot_fb)
        found = {(vals["kind"], vals["lot_id"]): vals for vals in vals_list}
        self.assertEqual(
            set(found),
            {
                ("present", lot["A"].id),
                ("present", lot["B"].id),
                ("present", lot["C"].id),
                ("present", lot["H"].id),
                ("moved", lot["A"].id),
                ("consumed", lot["B"].id),
                ("produced", self.lot_fb.id),
                ("delivered", lot["C"].id),
            },
        )
        self.assertEqual(found["present", lot["H"].id]["quantity"], 10)
        self.assertEqual(
            {key: found["moved", lot["A"].id][key] for key in ("location_id", "quantity", "date")},
            {"location_id": self.room_2.id, "quantity": 10, "date": at(5)},
        )
        self.assertEqual(
            {key: found["consumed", lot["B"].id][key] for key in ("quantity", "date")},
            {"quantity": 8, "date": at(7)},
        )
        self.assertEqual(found["produced", self.lot_fb.id]["quantity"], 6)
        self.assertEqual(
            {
                key: found["delivered", lot["C"].id][key]
                for key in ("partner_id", "quantity", "date")
            },
            {"partner_id": self.customer_1.id, "quantity": 4, "date": at(6)},
        )

    def test_hold_all_wherever_they_are(self):
        """CM-14: one call puts every exposed lot on hold at once, wherever it is,
        through qs_lot_hold with a traced decision and its reason: A, moved at 5:00 to
        cold room 2, is pending there at 8:00; FB, produced at 7:00 from B, is pending
        too; C, delivered at 6:00, is listed with its customer and quantity."""
        lot = self.lots
        with freeze_time(at(8)):
            held = self.room_1.with_user(self.controller)._qs_hold_exposed_lots(
                self.start, self.end, "Cold room 1 out of range"
            )
        exposed = lot["A"] | lot["B"] | lot["C"] | lot["H"] | self.lot_fb
        self.assertEqual(held, exposed)
        for item in exposed:
            self.assertEqual(item.qs_hold_state, "pending", item.name)
            decision = item.qs_hold_decision_ids
            self.assertRecordValues(
                decision,
                [{"decision_type": "hold", "user_id": self.controller.id, "date": at(8)}],
            )
            self.assertIn("Cold room 1 out of range", decision.reason)
            self.assertIn("Cold Room 1", decision.reason)
        for name in "DEG":
            self.assertEqual(lot[name].qs_hold_state, "available", name)
        quant = self.env["stock.quant"].search(
            [("lot_id", "=", lot["A"].id), ("quantity", ">", 0)]
        )
        self.assertEqual(quant.location_id, self.room_2)
        self.assertEqual(quant.available_quantity, 0)

    def test_screen_for_storekeeper_hold_for_hold_group(self):
        """CM-14, § 4.2: a storekeeper reads the list of exposed lots but cannot put
        them on hold; the hold group of qs_lot_hold can, from the same screen, and a lot
        already pending keeps its state and its one decision."""
        lot = self.lots
        screen = (
            self.env["qs.lot.recall.exposure"]
            .with_user(self.clerk)
            .create({"location_id": self.room_1.id, "date_from": self.start, "date_to": self.end})
        )
        screen.action_search()
        self.assertEqual(screen.lot_count, 5)
        self.assertEqual(
            screen.line_ids.filtered(lambda line: line.kind == "delivered").partner_id,
            self.customer_1,
        )
        screen.reason = "Cold room 1 out of range"
        with self.assertRaises(AccessError):
            screen.action_hold_all()
        self.assertEqual(lot["A"].qs_hold_state, "available")
        lot["A"].with_user(self.controller)._qs_decide("hold", "Checked first")
        screen = (
            self.env["qs.lot.recall.exposure"]
            .with_user(self.controller)
            .create(
                {
                    "location_id": self.room_1.id,
                    "date_from": self.start,
                    "date_to": self.end,
                    "reason": "Cold room 1 out of range",
                }
            )
        )
        screen.action_search()
        screen.action_hold_all()
        self.assertEqual(set(screen.line_ids.mapped("hold_state")), {"pending"})
        self.assertEqual(len(lot["A"].qs_hold_decision_ids), 1)
        self.assertEqual(len(self.lot_fb.qs_hold_decision_ids), 1)

    def test_each_lot_followed_from_its_own_entry(self):
        """CM-14: an exposed lot is followed from its own first presence in the
        location: lot Z, consumed elsewhere at 4:30 into lot Y, whose remainder enters
        cold room 1 at 5:00 during a 4:00 to 6:00 exposure, is held; Y, produced
        before Z was exposed, is neither listed nor held."""
        lot_z = self._lot("Z", self.milk)
        lot_y = self._lot("Y", self.yogurt)
        self._receive(lot_z, 10, self.supplier_1, at(10, days=-1))
        self._produce([(lot_z, 2)], (lot_y, 2), at(4, 30))
        self._transfer(
            self.warehouse.int_type_id, self.stock_loc, self.room_1, [(lot_z, 8)], when=at(5)
        )
        lots, vals_list = self.room_1._qs_recall_exposure(at(4), at(6))
        self.assertIn(lot_z, lots)
        self.assertNotIn(lot_y, lots)
        kinds = {(vals["kind"], vals["lot_id"]) for vals in vals_list}
        self.assertIn(("present", lot_z.id), kinds)
        self.assertNotIn(("consumed", lot_z.id), kinds)
        with freeze_time(at(8)):
            self.room_1.with_user(self.controller)._qs_hold_exposed_lots(
                at(4), at(6), "Cold room 1 out of range"
            )
        self.assertEqual(lot_z.qs_hold_state, "pending")
        self.assertEqual(lot_y.qs_hold_state, "available")
        # The three cases of the agro grid (MA-12) still hold over this period.
        self.assertEqual(self.lots["A"].qs_hold_state, "pending")
        self.assertEqual(self.lots["C"].qs_hold_state, "pending")
        self.assertEqual(self.lot_fb.qs_hold_state, "pending")

    def test_hold_needs_a_reason_and_a_period(self):
        """CM-14: the hold is a traced decision, with its reason; the period has a start
        before its end."""
        location = self.room_1.with_user(self.controller)
        with self.assertRaises(UserError):
            location._qs_hold_exposed_lots(self.start, self.end, " ")
        with self.assertRaises(UserError):
            location._qs_recall_exposure(self.end, self.start)
        self.assertEqual(self.lots["A"].qs_hold_state, "available")

    def test_move_within_the_location_counted_once(self):
        """CM-14: a lot moved from the shelf to the room during the period stays in the
        location: its quantity there is not counted a second time."""
        lot = self._lot("S", self.milk)
        self._receive(lot, 10, self.supplier_1, at(10, days=-1), self.shelf)
        self._transfer(
            self.warehouse.int_type_id, self.shelf, self.room_1, [(lot, 10)], when=at(6)
        )
        vals_list = self.room_1.with_user(self.clerk)._qs_recall_exposure(
            self.start, self.end
        )[1]
        self.assertEqual(
            [
                (vals["kind"], vals["quantity"], vals["date"])
                for vals in vals_list
                if vals["lot_id"] == lot.id
            ],
            [("present", 10, self.start)],
        )

    def test_lot_made_from_exposed_lot_followed_from_its_production(self):
        """CM-14 (spec inv. 6): exposed Q makes P at 5:00; 2 of P are delivered at 6:00,
        then P enters the room at 7:00 (present from then). P held exposed material
        from 5:00: its delivery at 6:00 is listed."""
        lot_q = self._lot("Q", self.milk)
        lot_p = self._lot("P", self.yogurt)
        self._receive(lot_q, 10, self.supplier_1, at(10, days=-1), self.room_1)
        self._produce([(lot_q, 2)], (lot_p, 10), at(5), self.room_1)
        self._deliver([(lot_p, 2)], self.address_1, at(6))
        self._transfer(
            self.warehouse.int_type_id, self.stock_loc, self.room_1, [(lot_p, 8)], when=at(7)
        )
        vals_list = self.room_1.with_user(self.clerk)._qs_recall_exposure(
            self.start, self.end
        )[1]
        self.assertIn(
            ("delivered", self.customer_1.id, 2, at(6)),
            [
                (vals["kind"], vals.get("partner_id"), vals["quantity"], vals["date"])
                for vals in vals_list
                if vals["lot_id"] == lot_p.id
            ],
        )
