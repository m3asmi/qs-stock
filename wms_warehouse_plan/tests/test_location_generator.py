# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Behavioural tests for the chamber location generator.

The chambers describe the plan; until this generator existed, nothing filled it,
and a chamber without positions is invisible to the Location proposal engine.
Since the chamber **is** the zone location, the generator no longer creates one:
it hangs racks under the chamber, and the chamber of each position follows from
the tree. Only the last test proves the whole chain; the others prove fields.
"""

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestLocationGenerator(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Generator = cls.env["wms.location.generator"]
        cls.Location = cls.env["stock.location"]
        cls.Engine = cls.env["wms.location.engine"]
        cls.stock_root = cls.env.ref("stock.stock_location_stock")
        # Des chambres propres au test, aucune donnée du plan de l'exploitant : deux
        # chambres de stockage bornées, une de préparation et un relais, tous
        # deux sans mur.
        cls.cat_frozen, cls.cat_fresh, _isolated = neutral_zone_categories(cls.env)
        cls.c1 = cls._create_chamber("CH-A", "storage", 9, 1, cls.cat_frozen)
        cls.c4 = cls._create_chamber("CH-B", "storage", 21, 4, cls.cat_frozen)
        cls.c6 = cls._create_chamber("CH-P", "preparation", 0, 6, cls.cat_fresh)
        cls.c7 = cls._create_chamber("CH-R", "relay", 0, 7, cls.cat_fresh)
        cls.storage_category = cls.env["stock.storage.category"].create(
            {"name": "Generated pallet position", "allow_new_product": "mixed"}
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @classmethod
    def _create_chamber(cls, code, chamber_type, wall, sequence, category):
        return cls.Location.create(
            {
                "name": "Chambre %s" % code,
                "usage": "internal",
                "location_id": cls.stock_root.id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": code,
                "wms_chamber_sequence": sequence,
                "wms_chamber_type": chamber_type,
                "wms_wall_position": wall,
                "wms_zone_category_id": category.id,
            }
        )

    def _wizard(self, chamber, **overrides):
        vals = {
            "chamber_id": chamber.id,
            "rack_start": 10,
            "rack_count": 1,
            "level_count": 1,
            "storage_category_id": self.storage_category.id,
        }
        vals.update(overrides)
        return self.Generator.create(vals)

    def _generate(self, chamber, **overrides):
        return self._wizard(chamber, **overrides)._wms_generate()

    def _positions(self, chamber):
        """Everything the chamber holds, the chamber itself excluded."""
        return self.Location.with_context(active_test=False).search(
            [("wms_chamber_id", "=", chamber.id), ("id", "!=", chamber.id)]
        )

    def _create_pallet(self, category, name):
        product = self.env["product.product"].create(
            {"name": name, "is_storable": True, "wms_zone_category_id": category.id}
        )
        owner = self.env["res.partner"].create({"name": "%s owner" % name})
        return self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "sanitary_category_id": category.id,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 10,
            }
        )

    # ------------------------------------------------------------------
    # Invariants
    # ------------------------------------------------------------------

    def test_the_chamber_is_the_zone_and_the_tree_says_so(self):
        """The address, and the shape that makes a bin a bin.

        The chamber no longer has a namesake below the stock root: it is the
        zone itself, and ``stock_location_zone`` reads the rest from the tree.
        """
        created, skipped = self._generate(self.c1)

        self.assertEqual(self.c1.wms_wall_position, 9)
        self.assertEqual(len(created), 9, "P01 to the wall, inclusive")
        self.assertEqual(skipped, 0)
        self.assertEqual(
            sorted(created.mapped("name")),
            ["CH-A-R10-E1-P%02d" % depth for depth in range(1, 10)],
        )

        rack = self.Location.search(
            [("location_id", "=", self.c1.id), ("name", "=", "CH-A-R10")]
        )
        self.assertTrue(self.c1.is_zone)
        self.assertEqual(self.c1.location_kind, "zone")
        self.assertEqual(rack.location_kind, "area")
        self.assertEqual(rack.location_id, self.c1, "The rack hangs on the chamber")
        self.assertEqual(set(created.mapped("location_kind")), {"bin"})
        self.assertEqual(set(created.mapped("location_id")), {rack})

    def test_the_address_is_written_with_hyphens(self):
        """Chamber-Rack-Level-Position, separated by hyphens: QA1-R10-E3-P07.

        The chamber code is one no client layer defines, so the test also
        runs where a client's chambers (C1, C2…) are installed.
        """
        chamber = self._create_chamber("QA1", "storage", 9, 2, self.cat_frozen)
        created, _skipped = self._generate(chamber, level_count=3)

        position = created.filtered(lambda loc: loc.name == "QA1-R10-E3-P07")
        self.assertEqual(len(position), 1)
        self.assertEqual(position.location_id.name, "QA1-R10")
        self.assertFalse(
            [name for name in created.mapped("name") if "_" in name],
            "No generated address keeps the underscore",
        )

    def test_underscore_addresses_are_hyphenated_and_not_generated_twice(self):
        """The upgrade renames what the generator wrote before the hyphen."""
        created, _skipped = self._generate(self.c1)
        rack = created.location_id
        # Back to the old shape, as a chamber generated before the change.
        rack.name = "CH-A_R10"
        for position in created:
            position.name = "CH-A_R10_E1_P%02d" % position.wms_depth_position
        foreign = self.Location.create(
            {"name": "CH-A_R10_note", "usage": "internal", "location_id": rack.id}
        )
        # A hyphen name already taken under the same parent stays untouched.
        taken = created[-1]
        self.Location.create(
            {"name": "CH-A-R10-E1-P09", "usage": "internal", "location_id": rack.id}
        )

        renamed = self.Generator._wms_hyphenate_legacy_addresses()

        self.assertEqual(renamed, 9, "The rack and 8 of the 9 positions")
        self.assertEqual(rack.name, "CH-A-R10")
        self.assertEqual(taken.name, "CH-A_R10_E1_P09")
        self.assertEqual(foreign.name, "CH-A_R10_note")
        for position in created - taken:
            self.assertRegex(position.name, r"^CH-A-R10-E1-P0[1-8]$")
            self.assertTrue(
                position.complete_name.endswith("/CH-A-R10/" + position.name),
                "The full name follows the rename",
            )
        self.assertEqual(self.Generator._wms_hyphenate_legacy_addresses(), 0)

        again, skipped = self._generate(self.c1)
        self.assertFalse(again, "Nothing is generated twice after the rename")
        self.assertEqual(skipped, 9)

    def test_a_rack_renamed_by_hand_is_found_by_its_positions(self):
        """The rack is known by what it holds, not by the name it was given."""
        created, _skipped = self._generate(self.c1)
        rack = created.location_id
        rack.name = "Allée nord"

        more, skipped = self._generate(self.c1, level_count=2)

        self.assertEqual(skipped, 9, "Level 1 is already there")
        self.assertEqual(len(more), 9, "Level 2 is created")
        self.assertEqual(more.location_id, rack, "Under the renamed rack")
        self.assertEqual(rack.name, "Allée nord", "The rack keeps its name")
        racks = self.Location.with_context(active_test=False).search(
            [("location_id", "=", self.c1.id)]
        )
        self.assertEqual(racks, rack, "No empty duplicate rack")

    def test_two_racks_holding_the_same_rack_code_are_refused(self):
        """Two candidates: the generator names them instead of choosing one."""
        created, _skipped = self._generate(self.c1)
        rack = created.location_id
        rack.name = "Allée nord"
        other = self.Location.create(
            {"name": "Allée sud", "usage": "internal", "location_id": self.c1.id}
        )
        created[-1].location_id = other

        with self.assertRaisesRegex(UserError, "Allée nord.*Allée sud|Allée sud.*Allée nord"):
            self._generate(self.c1, level_count=2)

    def test_a_legacy_rack_beside_its_hyphen_twin_is_left_alone(self):
        """C1_R10 cannot become C1-R10 when C1-R10 exists: nothing moves.

        The generator then knows the positions by their coordinates, not by
        their names: it creates none of them again under the empty twin.
        """
        created, _skipped = self._generate(self.c1)
        twin = created.location_id
        legacy = self.Location.create(
            {"name": "CH-A_R10", "usage": "internal", "location_id": self.c1.id}
        )
        for position in created:
            position.write(
                {
                    "location_id": legacy.id,
                    "name": "CH-A_R10_E1_P%02d" % position.wms_depth_position,
                }
            )
        # An archived position still holds its coordinates.
        created[0].active = False

        renamed = self.Generator._wms_hyphenate_legacy_addresses()

        self.assertEqual(renamed, 0)
        self.assertEqual(legacy.name, "CH-A_R10")
        self.assertEqual(set(created.mapped("location_id")), {legacy})
        self.assertEqual(
            sorted(created.mapped("name")),
            ["CH-A_R10_E1_P%02d" % depth for depth in range(1, 10)],
        )
        self.assertFalse(self.Location.search([("location_id", "=", twin.id)]))

        again, skipped = self._generate(self.c1)
        self.assertFalse(again, "No position is created at coordinates already held")
        self.assertEqual(skipped, 9)

    def test_only_a_position_holds_its_coordinates(self):
        """A location that is not a bin, at R10 E1 depth 1, leaves P01 missing."""
        block = self.Location.create(
            {
                "name": "Block R10",
                "usage": "internal",
                "location_id": self.c1.id,
                "rack": "R10",
                "level": "E1",
                "wms_depth_position": 1,
            }
        )
        self.Location.create(
            {"name": "Inside the block", "usage": "internal", "location_id": block.id}
        )
        self.assertNotEqual(block.location_kind, "bin")

        created, skipped = self._generate(self.c1)

        self.assertEqual(skipped, 0)
        self.assertIn("CH-A-R10-E1-P01", created.mapped("name"))

    def test_a_legacy_name_on_something_else_than_a_rack_is_left_alone(self):
        """A view called CH-A_R10 is not a rack the generator made."""
        view = self.Location.create(
            {"name": "CH-A_R10", "usage": "view", "location_id": self.c1.id}
        )
        child = self.Location.create(
            {"name": "CH-A_R10_E1_P01", "usage": "internal", "location_id": view.id}
        )

        renamed = self.Generator._wms_hyphenate_legacy_addresses()

        self.assertEqual(renamed, 0)
        self.assertEqual(view.name, "CH-A_R10")
        self.assertEqual(child.name, "CH-A_R10_E1_P01")

    def test_a_rack_name_taken_by_something_else_stops_the_generator(self):
        """No second CH-A-R10 beside a view of that name: the user is told."""
        self.Location.create(
            {"name": "CH-A-R10", "usage": "view", "location_id": self.c1.id}
        )

        with self.assertRaisesRegex(UserError, "CH-A-R10"):
            self._generate(self.c1)
        self.assertEqual(
            self.Location.search_count(
                [("location_id", "=", self.c1.id), ("name", "=", "CH-A-R10")]
            ),
            1,
        )

    def test_only_what_the_generator_could_write_is_renamed(self):
        """R00, E0, P00 or a padding the generator never writes stay as they are."""
        names = {}
        rack_zero = self.Location.create(
            {"name": "CH-A_R00", "usage": "internal", "location_id": self.c1.id}
        )
        rack_one = self.Location.create(
            {"name": "CH-A_R01", "usage": "internal", "location_id": self.c1.id}
        )
        for parent, name in (
            (rack_zero, "CH-A_R00_E1_P01"),
            (rack_one, "CH-A_R01_E0_P01"),
            (rack_one, "CH-A_R01_E1_P00"),
            (rack_one, "CH-A_R01_E1_P001"),
            (rack_one, "CH-A_R01_E01_P01"),
        ):
            location = self.Location.create(
                {"name": name, "usage": "internal", "location_id": parent.id}
            )
            names[location] = name

        renamed = self.Generator._wms_hyphenate_legacy_addresses()

        self.assertEqual(renamed, 1, "Only the rack CH-A_R01")
        self.assertEqual(rack_one.name, "CH-A-R01")
        self.assertEqual(rack_zero.name, "CH-A_R00")
        for location, name in names.items():
            self.assertEqual(location.name, name)

    def test_belonging_is_read_from_the_tree_not_written(self):
        """The whole point of the change: no value to set, none to contradict."""
        created, _skipped = self._generate(self.c1)
        position = created[0]
        rack = position.location_id

        self.assertEqual(position.wms_chamber_id, self.c1)
        self.assertEqual(rack.wms_chamber_id, self.c1, "An intermediate level too")
        self.assertEqual(self.c1.wms_chamber_id, self.c1, "A chamber is its own")

        # Moving the rack re-points every position under it, untouched.
        rack.write({"location_id": self.c4.id})
        self.assertEqual(position.wms_chamber_id, self.c4)

        # Renaming the chamber changes nothing at all.
        self.c4.write({"name": "Chambre 4 renommée"})
        self.assertEqual(position.wms_chamber_id, self.c4)

    def test_every_field_the_engine_and_the_map_require_is_written(self):
        created, _skipped = self._generate(self.c1, level_count=2)
        p07 = created.filtered(lambda loc: loc.name == "CH-A-R10-E2-P07")
        self.assertEqual(len(p07), 1)

        self.assertEqual(p07.usage, "internal")
        self.assertEqual(p07.wms_chamber_id, self.c1)
        self.assertEqual(p07.wms_depth_position, 7)
        self.assertEqual(p07.storage_category_id, self.storage_category)
        self.assertEqual(
            p07.wms_effective_zone_category_id,
            self.c1.wms_zone_category_id,
            "Inherited from the chamber, never copied onto the position",
        )
        self.assertEqual(p07.corridor, "CH-A")
        self.assertEqual(p07.rack, "R10")
        self.assertEqual(p07.level, "E2")
        # Une seule profondeur, deux lecteurs.
        self.assertEqual(p07.posy, p07.wms_depth_position)
        self.assertEqual(p07.posx, 10)
        self.assertEqual(p07.posz, 2)

    def test_rerunning_creates_nothing_and_moves_nothing(self):
        first, _skipped = self._generate(self.c1)
        before = {loc.id: (loc.name, loc.wms_depth_position) for loc in first}
        first[0].action_archive()

        second, skipped = self._generate(self.c1)

        self.assertFalse(second, "A second run creates nothing")
        self.assertEqual(skipped, 9, "Every position, archived ones included")
        after = {
            loc.id: (loc.name, loc.wms_depth_position)
            for loc in self._positions(self.c1)
            if loc.id in before
        }
        self.assertEqual(before, after, "No name and no depth moved")

    def test_a_position_holding_stock_is_never_touched(self):
        created, _skipped = self._generate(self.c1)
        position = created.filtered(lambda loc: loc.name == "CH-A-R10-E1-P03")
        product = self.env["product.product"].create(
            {
                "name": "Stored carton",
                "is_storable": True,
                "wms_zone_category_id": self.c1.wms_zone_category_id.id,
            }
        )
        quant = self.env["stock.quant"].create(
            {"product_id": product.id, "location_id": position.id, "quantity": 12.0}
        )
        other_category = self.env["stock.storage.category"].create(
            {"name": "Another category", "allow_new_product": "same"}
        )

        second, skipped = self._generate(self.c1, storage_category_id=other_category.id)

        self.assertFalse(second)
        self.assertEqual(skipped, 9)
        self.assertEqual(position.storage_category_id, self.storage_category)
        self.assertTrue(quant.exists())
        self.assertEqual(quant.quantity, 12.0)

    def test_depths_stop_at_the_wall(self):
        created, _skipped = self._generate(self.c1)
        self.assertEqual(max(created.mapped("wms_depth_position")), 9)
        self.assertEqual(min(created.mapped("wms_depth_position")), 1)

        with self.assertRaises(ValidationError):
            self._wizard(self.c1, depth_to=10)

    def test_a_chamber_without_a_wall_is_refused_and_says_why(self):
        """Generating zero position silently would read as success."""
        for chamber in (self.c6, self.c7):
            with self.assertRaises(UserError):
                self._generate(chamber)
            self.assertFalse(self._positions(chamber))

    def test_a_location_that_is_not_a_chamber_is_refused(self):
        plain = self.Location.create(
            {
                "name": "Un emplacement ordinaire",
                "usage": "internal",
                "location_id": self.stock_root.id,
            }
        )
        with self.assertRaises(UserError):
            self._wizard(plain)._wms_generate()

    def test_suggest_locations_returns_a_generated_position(self):
        """The assertion that proves the chain, not the fields."""
        created, _skipped = self._generate(self.c1)
        compatible = self._create_pallet(self.c1.wms_zone_category_id, "Frozen fish")

        suggested = self.Engine.suggest_locations(compatible, limit=20)

        self.assertTrue(suggested, "The engine proposes something at all")
        self.assertTrue(
            set(suggested.ids) & set(created.ids),
            "A pallet compatible with C1 is offered a position generated in C1",
        )

        incompatible = self._create_pallet(
            self.cat_fresh, "Fresh veg"
        )
        self.assertFalse(
            set(self.Engine.suggest_locations(incompatible, limit=20).ids)
            & set(created.ids),
            "The sanitary filter still excludes what C1 may not hold",
        )

    def test_two_chambers_never_produce_the_same_address(self):
        c1_created, _c1_skipped = self._generate(self.c1)
        c4_created, _c4_skipped = self._generate(self.c4)

        self.assertEqual(len(c4_created), self.c4.wms_wall_position)
        self.assertFalse(
            set(c1_created.mapped("complete_name"))
            & set(c4_created.mapped("complete_name"))
        )
        self.assertTrue(all(n.startswith("CH-A-") for n in c1_created.mapped("name")))
        self.assertTrue(all(n.startswith("CH-B-") for n in c4_created.mapped("name")))

    def test_the_button_opens_the_positions_it_just_created(self):
        wizard = self._wizard(self.c1)
        action = wizard.action_generate()

        self.assertEqual(action["res_model"], "stock.location")
        self.assertEqual(action["domain"], [("wms_chamber_id", "=", self.c1.id)])
        self.assertIn("9", action["name"])
        self.assertIn("CH-A", action["name"])

        again = self._wizard(self.c1).action_generate()
        self.assertIn("0", again["name"], "Nothing created on the second run")

    def test_the_wizard_takes_the_chamber_it_was_opened_on(self):
        """What the list button and the form header pass: active_model/active_id."""
        wizard = self.Generator.with_context(
            active_model="stock.location", active_id=self.c1.id
        ).create({"storage_category_id": self.storage_category.id})

        self.assertEqual(wizard.chamber_id, self.c1)
        self.assertEqual(wizard.depth_to, 9, "Bounded by the chamber wall")

    def test_the_preview_counts_what_the_run_will_create(self):
        wizard = self._wizard(self.c1, rack_count=3, level_count=2)
        self.assertEqual(wizard.depth_to, 9, "Defaulted from the chamber wall")
        self.assertEqual(wizard.position_count, 3 * 2 * 9)

        created, _skipped = wizard._wms_generate()
        self.assertEqual(len(created), 54)
        self.assertEqual(sorted(set(created.mapped("rack"))), ["R10", "R11", "R12"])
        self.assertEqual(sorted(set(created.mapped("level"))), ["E1", "E2"])
