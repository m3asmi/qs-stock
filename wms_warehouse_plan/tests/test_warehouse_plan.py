# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Behavioral tests for the physical chamber plan and proposal boundary.

The warehouse plan gives each storage ``Emplacement`` a structured chamber and
depth. Its category remains the input of the Compatibility matrix used by the
Location proposal engine.

The chambers and categories are created here, not read from the operator's plan: the
data itself (C1 to C9, their ONSSA categories) is checked by the deployment's acceptance tests.
"""

from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import (
    create_zone_category,
    neutral_zone_categories,
)


@tagged("-at_install", "post_install")
class TestWarehousePlan(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        cls.stock_root = cls.env.ref("stock.stock_location_stock")
        cls.Engine = cls.env["wms.location.engine"]
        # Deux catégories incompatibles entre elles, et une troisième propre à
        # la chambre C, incompatible avec les deux : aucun référentiel
        # réglementaire n'entre dans le calcul du plan.
        cls.cat_frozen, cls.cat_fresh, _isolated = neutral_zone_categories(cls.env)
        cls.cat_chamber_c = create_zone_category(
            cls.env,
            "Chambre C (test)",
            "TEST_CHAMBER_C",
            cls.cat_frozen | cls.cat_fresh,
        )
        cls.c1 = cls._create_chamber(
            "CH-A",
            wall=9,
            wms_chamber_sequence=1,
            wms_zone_category_id=cls.cat_frozen.id,
        )
        cls.c2 = cls._create_chamber(
            "CH-B",
            wall=21,
            wms_chamber_sequence=2,
            wms_zone_category_id=cls.cat_frozen.id,
        )
        cls.c3 = cls._create_chamber(
            "CH-C",
            wall=7,
            wms_chamber_sequence=3,
            wms_zone_category_id=cls.cat_chamber_c.id,
        )
        cls.c6 = cls._create_chamber(
            "CH-P",
            chamber_type="preparation",
            wall=0,
            wms_chamber_sequence=6,
            wms_zone_category_id=cls.cat_fresh.id,
        )
        cls.stock_location = cls.Location.create(
            {
                "name": "TASK-071 isolated storage zone",
                "usage": "internal",
                "location_id": cls.stock_root.id,
                "is_zone": True,
            }
        )

    @classmethod
    def _create_chamber(cls, code, chamber_type="storage", wall=9, **overrides):
        """Une chambre est un emplacement-zone, depuis la tâche 004."""
        vals = {
            "name": overrides.pop("name", "Chambre %s" % code),
            "usage": "internal",
            "location_id": cls.stock_root.id,
            "is_zone": True,
            "wms_is_chamber": True,
            "wms_chamber_code": code,
            "wms_chamber_type": chamber_type,
            "wms_wall_position": wall,
        }
        vals.update(overrides)
        return cls.Location.create(vals)

    def _location_vals(self, chamber=None, depth=None, **overrides):
        """Appartenir à une chambre, c'est être dessous : il n'y a plus de champ.

        Le parent devient donc la chambre elle-même, qui est la zone. Sans
        chambre, la zone de test isolée fait l'affaire comme avant.
        """
        vals = {
            "name": overrides.pop(
                "name",
                "%s_R10_E3_P%02d" % (chamber.wms_chamber_code, depth)
                if chamber and depth
                else "Legacy location",
            ),
            "usage": "internal",
            "location_id": chamber.id if chamber else self.stock_location.id,
        }
        if depth is not None:
            vals["wms_depth_position"] = depth
        vals.update(overrides)
        return vals

    def _create_storage_category(self, name="Reusable position"):
        return self.env["stock.storage.category"].create(
            {"name": name, "allow_new_product": "mixed"}
        )

    def _create_product(self, name, category):
        return self.env["product.product"].create(
            {
                "name": name,
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )

    def _create_pallet(self, product, category, owner_name="Test Owner"):
        owner = self.env["res.partner"].create({"name": owner_name})
        return self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "sanitary_category_id": category.id,
                "dimension_id": self.env.ref(
                    "wms_pallet.pallet_dimension_euro"
                ).id,
                "carton_qty": 10,
            }
        )

    def _create_stock_user(self, name, login, group_xmlid):
        return self.env["res.users"].with_context(no_reset_password=True).create(
            {
                "name": name,
                "login": login,
                "group_ids": [(6, 0, [self.env.ref(group_xmlid).id])],
            }
        )

    def _assert_stock_preserved(self, location, quant, quantity):
        self.assertTrue(location.active, "Neutralization must not archive the location")
        self.assertTrue(location.exists(), "The location and its history remain visible")
        self.assertTrue(quant.exists(), "Existing stock must not be deleted")
        self.assertEqual(quant.quantity, quantity)
        self.assertEqual(quant.location_id, location)

    def test_storage_chamber_requires_positive_wall_position(self):
        """INV-098 preservation and attempted violations on chamber data."""
        category = self.cat_frozen
        with self.assertRaises(ValidationError):
            self._create_chamber(
                "CX-NO-WALL",
                wall=0,
                name="Unbounded storage chamber",
                wms_zone_category_id=category.id,
            )
        with self.assertRaises(ValidationError):
            self._create_chamber(
                "CX-WALL-ZERO",
                wall=-1,
                name="Invalid storage chamber",
                wms_zone_category_id=category.id,
            )
        with self.assertRaises(ValidationError):
            self._create_chamber(
                "CX-NOT-A-ZONE",
                is_zone=False,
                name="Chamber that is not a zone",
                wms_zone_category_id=category.id,
            )

    def test_flow_065_depth_at_wall_is_valid_and_beyond_wall_is_refused(self):
        """FLOW-065 / INV-098: C1 accepts P09 and rejects P12 naming P09."""
        c1 = self.c1
        at_wall = self.Location.create(self._location_vals(c1, 9))
        self.assertEqual(at_wall.wms_depth_position, c1.wms_wall_position)

        with self.assertRaisesRegex(ValidationError, "CH-A.*P09"):
            self.Location.create(self._location_vals(c1, 12))

    def test_suggest_locations_uses_chamber_category_without_location_copy(self):
        c1 = self.c1
        location = self.Location.create(
            self._location_vals(
                c1,
                3,
                storage_category_id=self._create_storage_category(
                    "Chamber-only candidate"
                ).id,
            )
        )
        self.assertFalse(location.wms_zone_category_id)

        compatible = self._create_pallet(
            self._create_product("Frozen fish chamber", c1.wms_zone_category_id),
            c1.wms_zone_category_id,
            owner_name="Chamber compatible owner",
        )
        incompatible_category = self.cat_fresh
        incompatible = self._create_pallet(
            self._create_product("Fresh veg chamber", incompatible_category),
            incompatible_category,
            owner_name="Chamber incompatible owner",
        )

        self.assertIn(location, self.Engine.suggest_locations(compatible, limit=20))
        self.assertNotIn("sans catégorie", self.Engine.explain(compatible, location))
        self.assertNotIn(
            location, self.Engine.suggest_locations(incompatible, limit=20)
        )
        self.assertIn("incompatible", self.Engine.explain(incompatible, location))

    def test_inactive_chamber_category_fails_closed(self):
        c3 = self.c3
        location = self.Location.create(
            self._location_vals(
                c3,
                4,
                storage_category_id=self._create_storage_category(
                    "Inactive category candidate"
                ).id,
            )
        )
        pallet = self._create_pallet(
            self._create_product(
                "Inactive category PAOA", c3.wms_zone_category_id
            ),
            c3.wms_zone_category_id,
            owner_name="Inactive category owner",
        )

        c3.wms_zone_category_id.active = False

        self.assertNotIn(
            location, self.Engine.suggest_locations(pallet, limit=20)
        )
        self.assertIn("inactive", self.Engine.explain(pallet, location))

    def test_suggest_locations_keeps_legacy_location_category_without_chamber(self):
        category = self.cat_fresh
        location = self.Location.create(
            self._location_vals(
                name="Legacy vegetaux location",
                wms_zone_category_id=category.id,
                storage_category_id=self._create_storage_category(
                    "Legacy category candidate"
                ).id,
            )
        )
        compatible = self._create_pallet(
            self._create_product("Legacy veg", category),
            category,
            owner_name="Legacy compatible owner",
        )
        incompatible_category = self.c1.wms_zone_category_id
        incompatible = self._create_pallet(
            self._create_product("Legacy fish", incompatible_category),
            incompatible_category,
            owner_name="Legacy incompatible owner",
        )

        self.assertIn(location, self.Engine.suggest_locations(compatible, limit=20))
        self.assertNotIn(
            location, self.Engine.suggest_locations(incompatible, limit=20)
        )

    def test_suggest_locations_fails_closed_when_chamber_and_location_disagree(self):
        c1 = self.c1
        mismatch = self.cat_fresh
        location = self.Location.create(
            self._location_vals(
                c1,
                4,
                wms_zone_category_id=mismatch.id,
                storage_category_id=self._create_storage_category(
                    "Disagreement candidate"
                ).id,
            )
        )
        compatible = self._create_pallet(
            self._create_product("Fish disagreement", c1.wms_zone_category_id),
            c1.wms_zone_category_id,
            owner_name="Disagreement owner",
        )
        inverse = self._create_pallet(
            self._create_product("Veg disagreement", mismatch),
            mismatch,
            owner_name="Inverse disagreement owner",
        )

        self.assertNotIn(location, self.Engine.suggest_locations(compatible, limit=20))
        self.assertNotIn(location, self.Engine.suggest_locations(inverse, limit=20))
        self.assertIn("incohérente", self.Engine.explain(inverse, location))

    def test_category_conflicts_do_not_starve_the_candidate_window(self):
        c1 = self.c1
        mismatch = self.cat_fresh
        storage_category = self._create_storage_category("Bounded SQL candidates")
        for index in range(self.Engine._WMS_CANDIDATE_WINDOW):
            self.Location.create(
                self._location_vals(
                    c1,
                    index + 1,
                    name="AAA conflict %02d" % index,
                    wms_zone_category_id=mismatch.id,
                    storage_category_id=storage_category.id,
                )
            )
        valid = self.Location.create(
            self._location_vals(
                c1,
                8,
                name="ZZZ valid chamber-only location",
                storage_category_id=storage_category.id,
            )
        )
        pallet = self._create_pallet(
            self._create_product("Window fish", c1.wms_zone_category_id),
            c1.wms_zone_category_id,
            owner_name="Window owner",
        )

        self.assertEqual(self.Engine.suggest_locations(pallet, limit=1), valid)

    def test_depth_bound_is_enforced_on_location_and_chamber_updates(self):
        """INV-098 cannot be bypassed by changing either side after create."""
        c2 = self.c2
        location = self.Location.create(self._location_vals(c2, 21))
        with self.assertRaises(ValidationError):
            location.wms_depth_position = 22
        with self.assertRaises(ValidationError):
            c2.wms_wall_position = 20

    def test_negative_depth_is_refused_and_zero_means_no_depth(self):
        """INV-099 : P01 est la première position ; une profondeur négative est
        refusée, zéro veut dire « aucune profondeur déclarée » (un rayonnage
        sous une chambre). Partie calcul du test de donnée de la recette du déploiement."""
        location = self.Location.create(self._location_vals(self.c1, 1))
        self.assertEqual(location.wms_depth_position, 1)
        with self.assertRaises(ValidationError):
            self.Location.create(self._location_vals(self.c1, -1))
        rack = self.Location.create(
            self._location_vals(self.c1, 0, name="CH-A_R99")
        )
        self.assertEqual(rack.wms_chamber_id, self.c1)
        self.assertFalse(rack.wms_depth_position)

    def test_chamber_without_wall_has_no_depth_bound(self):
        """Une chambre sans mur déclaré accepte toute profondeur positive."""
        self.assertFalse(self.c6.wms_wall_position)
        location = self.Location.create(self._location_vals(self.c6, 999))
        self.assertEqual(location.wms_depth_position, 999)

    def test_flow_066_inactive_candidate_keeps_stock_and_history(self):
        """FLOW-066 / INV-100: neutralize without archiving or deleting stock."""
        c1 = self.c1
        location = self.Location.create(
            self._location_vals(
                c1,
                2,
                wms_zone_category_id=c1.wms_zone_category_id.id,
                storage_category_id=self._create_storage_category(
                    "FLOW-066 reusable position"
                ).id,
            )
        )
        product = self._create_product("Frozen fish FLOW-066", c1.wms_zone_category_id)
        pallet = self._create_pallet(
            product,
            c1.wms_zone_category_id,
            owner_name="FLOW-066 Owner",
        )
        quant = self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": location.id,
                "quantity": 10.0,
            }
        )

        before = self.Engine.suggest_locations(pallet, limit=100)
        self.assertIn(location, before)
        location.wms_inactive_reason = "maintenance"
        after = self.Engine.suggest_locations(pallet, limit=100)

        self.assertNotIn(location, after)
        self._assert_stock_preserved(location, quant, 10.0)

    def test_chamber_access_is_read_only_for_stock_users(self):
        """The reference is readable by operators and maintained by stock managers."""
        stock_user = self._create_stock_user(
            "Warehouse plan reader",
            "warehouse-plan-reader",
            "stock.group_stock_user",
        )
        chamber = self.c6
        # Les chambres sont des emplacements : ce sont les droits natifs de
        # `stock.location` qui s'appliquent — lecture pour tout utilisateur,
        # écriture au seul responsable. L'ACL propre au modèle a disparu avec
        # le modèle, sans rien relâcher.
        self.assertTrue(
            self.Location.with_user(stock_user).search(
                [("wms_is_chamber", "=", True)], limit=1
            )
        )
        with self.assertRaises(AccessError):
            self.Location.with_user(stock_user).create(
                {
                    "name": "Unauthorized chamber",
                    "usage": "internal",
                    "location_id": self.stock_root.id,
                    "is_zone": True,
                    "wms_is_chamber": True,
                    "wms_chamber_code": "NO-ACCESS",
                    "wms_chamber_type": "preparation",
                }
            )
        with self.assertRaises(AccessError):
            chamber.with_user(stock_user).write({"name": "Still blocked"})
        with self.assertRaises(AccessError):
            chamber.with_user(stock_user).unlink()

    def test_stock_manager_can_create_write_and_unlink_chambers(self):
        manager = self._create_stock_user(
            "Warehouse plan manager",
            "warehouse-plan-manager",
            "stock.group_stock_manager",
        )
        category = self.cat_fresh
        chamber = self.Location.with_user(manager).create(
            {
                "name": "Managed chamber",
                "usage": "internal",
                "location_id": self.stock_root.id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "C-MGR",
                "wms_chamber_type": "preparation",
                "wms_zone_category_id": category.id,
            }
        )

        self.assertEqual(chamber.name, "Managed chamber")
        chamber.with_user(manager).write({"name": "Managed chamber updated"})
        self.assertEqual(chamber.name, "Managed chamber updated")
        chamber.with_user(manager).unlink()
        self.assertFalse(chamber.exists())

    # ------------------------------------------------------------------
    # Occupation par chambre
    # ------------------------------------------------------------------

    def test_chamber_occupancy_counts_positions_by_state(self):
        """Une chambre peuplée distingue positions libres, occupées et
        neutralisées, comptées séparément les unes des autres."""
        c1 = self.c1
        free = self.Location.create(self._location_vals(c1, 1, name="CH-A_OCC_FREE"))
        occupied = self.Location.create(
            self._location_vals(c1, 2, name="CH-A_OCC_FILLED")
        )
        neutralized = self.Location.create(
            self._location_vals(c1, 3, name="CH-A_OCC_NEUTRAL")
        )
        # Occuper réellement une position : c'est la manière dont
        # `stock_location_fill_state` calcule `fill_state`, pas une valeur
        # saisie à la main.
        product = self._create_product(
            "Chamber occupancy product", c1.wms_zone_category_id
        )
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": occupied.id,
                "quantity": 5.0,
            }
        )
        neutralized.wms_inactive_reason = "maintenance"

        self.assertEqual(occupied.fill_state, "filled")
        self.assertEqual(free.fill_state, "empty")
        self.assertEqual(c1.wms_chamber_position_count, 3)
        self.assertEqual(c1.wms_chamber_occupied_count, 1)
        self.assertEqual(c1.wms_chamber_free_count, 1)
        self.assertEqual(c1.wms_chamber_neutralized_count, 1)

    def test_chamber_occupancy_is_zero_without_error_on_an_empty_chamber(self):
        """Une chambre sans aucune position affiche des zéros, jamais une erreur."""
        empty_chamber = self._create_chamber("CX-EMPTY-OCC", wall=5)
        self.assertEqual(empty_chamber.wms_chamber_position_count, 0)
        self.assertEqual(empty_chamber.wms_chamber_occupied_count, 0)
        self.assertEqual(empty_chamber.wms_chamber_free_count, 0)
        self.assertEqual(empty_chamber.wms_chamber_neutralized_count, 0)

    def test_chamber_occupancy_fields_stay_zero_on_a_plain_location(self):
        """Sur un emplacement qui n'est pas une chambre, les compteurs restent
        à zéro : la fiche emplacement ordinaire n'est pas polluée."""
        plain = self.Location.create(self._location_vals())
        self.assertFalse(plain.wms_is_chamber)
        self.assertEqual(plain.wms_chamber_position_count, 0)
        self.assertEqual(plain.wms_chamber_occupied_count, 0)
        self.assertEqual(plain.wms_chamber_free_count, 0)
        self.assertEqual(plain.wms_chamber_neutralized_count, 0)

    def test_neutralized_position_is_not_double_counted_as_occupied(self):
        """Une position neutralisée reste hors des compteurs occupée/libre,
        même lorsqu'elle porte encore du stock : la neutralisation est un
        état à part, pas une variante de l'occupation."""
        c1 = self.c1
        neutralized = self.Location.create(
            self._location_vals(c1, 4, name="CH-A_OCC_NEUTRAL_WITH_STOCK")
        )
        product = self._create_product(
            "Neutralized occupancy product", c1.wms_zone_category_id
        )
        self.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": neutralized.id,
                "quantity": 3.0,
            }
        )
        neutralized.wms_inactive_reason = "maintenance"

        self.assertEqual(neutralized.fill_state, "filled")
        self.assertEqual(c1.wms_chamber_position_count, 1)
        self.assertEqual(c1.wms_chamber_neutralized_count, 1)
        self.assertEqual(c1.wms_chamber_occupied_count, 0)
        self.assertEqual(c1.wms_chamber_free_count, 0)
