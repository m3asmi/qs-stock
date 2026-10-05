# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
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
            ["CH-A_R10_E1_P%02d" % depth for depth in range(1, 10)],
        )

        rack = self.Location.search(
            [("location_id", "=", self.c1.id), ("name", "=", "CH-A_R10")]
        )
        self.assertTrue(self.c1.is_zone)
        self.assertEqual(self.c1.location_kind, "zone")
        self.assertEqual(rack.location_kind, "area")
        self.assertEqual(rack.location_id, self.c1, "The rack hangs on the chamber")
        self.assertEqual(set(created.mapped("location_kind")), {"bin"})
        self.assertEqual(set(created.mapped("location_id")), {rack})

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
        p07 = created.filtered(lambda loc: loc.name == "CH-A_R10_E2_P07")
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
        position = created.filtered(lambda loc: loc.name == "CH-A_R10_E1_P03")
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
        self.assertTrue(all(n.startswith("CH-A_") for n in c1_created.mapped("name")))
        self.assertTrue(all(n.startswith("CH-B_") for n in c4_created.mapped("name")))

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
