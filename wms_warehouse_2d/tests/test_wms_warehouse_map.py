# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""
Tests for wms.warehouse.map.get_map_data().

These are Python-only unit tests; JS/OWL behaviour is validated manually
in Chromium per the task spec (no headless JS test harness available).
"""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests.common import TransactionCase
from odoo.tools.translate import code_translations


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec wms_onssa_ma ;
    aucun des deux n'est une dépendance de ce module, d'où la double garde.
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


def _wms_chamber_category_vals(env):
    """Catégorie sanitaire d'une chambre, là où le champ existe.

    Celle de wms_onssa_ma quand il est installé, sinon une catégorie du
    mécanisme générique de wms_zone_constraint : la porte de test retient ce
    module sans wms_onssa_ma dès que wms_stock_snapshot change.
    """
    if "wms_zone_category_id" not in env["stock.location"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    if not category:
        Category = env["wms.zone.category"]
        category = Category.search([("code", "=", "TEST_2D_AMBIANT")], limit=1)
        category = category or Category.create(
            {"name": "Ambiant (test plan 2D)", "code": "TEST_2D_AMBIANT"}
        )
    return {"wms_zone_category_id": category.id}


class TestWmsWarehouseMap(TransactionCase):
    """Test the wms.warehouse.map service model."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.MapService = cls.env["wms.warehouse.map"]

        # Create a minimal warehouse / location tree
        cls.warehouse = cls.env.ref("stock.warehouse0")

        # Parent internal location
        cls.parent_loc = cls.env["stock.location"].create(
            {
                "name": "TEST ZONE",
                "usage": "internal",
                "location_id": cls.warehouse.lot_stock_id.location_id.id,
            }
        )

        # Location A: corridor=A, rack=01
        cls.loc_a = cls.env["stock.location"].create(
            {
                "name": "A-01",
                "usage": "internal",
                "location_id": cls.parent_loc.id,
                "corridor": "A",
                "rack": "01",
            }
        )

        # Location B: corridor=A, rack=02
        cls.loc_b = cls.env["stock.location"].create(
            {
                "name": "A-02",
                "usage": "internal",
                "location_id": cls.parent_loc.id,
                "corridor": "A",
                "rack": "02",
            }
        )

        # Location C: no position — should be excluded
        cls.loc_no_pos = cls.env["stock.location"].create(
            {
                "name": "NO-POS",
                "usage": "internal",
                "location_id": cls.parent_loc.id,
            }
        )

        # In Odoo 19, storable products = type='consu' + is_storable=True
        cls.product = cls.env["product.product"].create(
            {
                "name": "Test Pallet",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client TEST"})

    def test_get_map_data_returns_structure(self):
        """get_map_data() returns dict with locations list and meta dict."""
        result = self.MapService.get_map_data()
        self.assertIn("locations", result)
        self.assertIn("meta", result)
        self.assertIsInstance(result["locations"], list)
        meta = result["meta"]
        self.assertIn("corridors", meta)
        self.assertIn("racks", meta)
        self.assertIn("total", meta)

    def test_locations_with_position_included(self):
        """Locations with corridor or rack appear in the result."""
        result = self.MapService.get_map_data()
        ids_returned = {loc["id"] for loc in result["locations"]}
        self.assertIn(self.loc_a.id, ids_returned)
        self.assertIn(self.loc_b.id, ids_returned)

    def test_location_without_position_excluded(self):
        """Locations with no corridor and no rack are excluded from the map."""
        result = self.MapService.get_map_data()
        ids_returned = {loc["id"] for loc in result["locations"]}
        self.assertNotIn(self.loc_no_pos.id, ids_returned)

    def test_location_dict_keys(self):
        """Each location dict has the required keys."""
        result = self.MapService.get_map_data()
        required_keys = {
            "id",
            "name",
            "display_name",
            "corridor",
            "row",
            "rack",
            "level",
            "fill_state",
            "fill_state_label",
            "fill_percent",
            "top_products",
            "owner_breakdown",
            "quant_count",
        }
        for loc in result["locations"]:
            missing = required_keys - set(loc.keys())
            self.assertFalse(
                missing,
                msg=f"Location dict missing keys: {missing}",
            )

    def test_fill_state_normalized_values(self):
        """fill_state values are one of the five normalised variants."""
        # Une position mise hors service, comme en porte le plan d'adressage
        # d'un client : sans elle, la base de la porte n'en a aucune et
        # l'état « blocked » n'est jamais lu ici.
        blocked = self.env["stock.location"].create(
            {
                "name": "A-03",
                "usage": "internal",
                "location_id": self.parent_loc.id,
                "corridor": "A",
                "rack": "03",
                "wms_inactive_reason": "maintenance",
            }
        )
        # Les états que `_wms_fill_bucket` produit, et rien d'autre.
        valid_states = {"empty", "partial", "full", "blocked", "unknown"}
        result = self.MapService.get_map_data()
        for loc in result["locations"]:
            self.assertIn(
                loc["fill_state"],
                valid_states,
                msg=f"Unexpected fill_state '{loc['fill_state']}' for {loc['name']}",
            )
        produced = {
            loc["fill_state"] for loc in result["locations"] if loc["id"] == blocked.id
        }
        self.assertEqual(produced, {"blocked"})

    def test_meta_corridors_and_racks_sorted(self):
        """Meta lists corridors and racks in sorted order."""
        result = self.MapService.get_map_data()
        corridors = result["meta"]["corridors"]
        racks = result["meta"]["racks"]
        self.assertEqual(corridors, sorted(corridors))
        self.assertEqual(racks, sorted(racks))

    def test_owner_filter_scopes_quants(self):
        """Passing owner_id filters stock.quant domain to that owner."""
        # Create a quant owned by our test owner in loc_a
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_a.id,
                "quantity": 10.0,
                "owner_id": self.owner.id,
            }
        )
        # With owner filter: loc_a should have quant_count >= 1
        result = self.MapService.get_map_data(owner_id=self.owner.id)
        loc_a_data = next(
            (loc for loc in result["locations"] if loc["id"] == self.loc_a.id), None
        )
        self.assertIsNotNone(loc_a_data, "loc_a missing in filtered result")
        self.assertGreaterEqual(loc_a_data["quant_count"], 1)

    def test_owner_filter_hides_other_owner_occupancy_and_content(self):
        """Owner-only positions are empty; mixed positions show selected stock."""
        other_owner = self.env["res.partner"].create({"name": "Other Client"})
        other_product = self.env["product.product"].create(
            {
                "name": "Other Product",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(self.env),
            }
        )
        other_only = self._capped_location("OTHER", slots=4)
        mixed = self._capped_location("MIXED", slots=4)
        Quant = self.env["stock.quant"]
        for location, owner, product, package_name in (
            (other_only, other_owner, other_product, "OTHER-PALLET"),
            (mixed, other_owner, other_product, "MIXED-OTHER-PALLET"),
            (mixed, self.owner, self.product, "MIXED-SELECTED-PALLET"),
        ):
            package = self.env["stock.package"].create({"name": package_name})
            Quant.create(
                {
                    "product_id": product.id,
                    "location_id": location.id,
                    "package_id": package.id,
                    "quantity": 7,
                    "owner_id": owner.id,
                }
            )
        # A location without configured capacity still has a global fill_state.
        Quant.create(
            {
                "product_id": other_product.id,
                "location_id": self.loc_a.id,
                "quantity": 7,
                "owner_id": other_owner.id,
            }
        )

        unfiltered = self.MapService.get_map_data()
        by_id = {entry["id"]: entry for entry in unfiltered["locations"]}
        self.assertEqual(by_id[other_only.id]["fill_percent"], 25)
        self.assertEqual(by_id[mixed.id]["fill_percent"], 50)

        result = self.MapService.get_map_data(owner_id=self.owner.id)
        by_id = {entry["id"]: entry for entry in result["locations"]}
        for location in (other_only, self.loc_a):
            entry = by_id[location.id]
            self.assertEqual(entry["fill_percent"], 0)
            self.assertEqual(entry["fill_state"], "empty")
            self.assertEqual(entry["quant_count"], 0)
            self.assertFalse(entry["top_products"])
            self.assertFalse(entry["owner_breakdown"])
            self.assertFalse(entry["pallet_refs"])

        entry = by_id[mixed.id]
        self.assertEqual(entry["fill_percent"], 25)
        self.assertEqual(entry["quant_count"], 1)
        self.assertEqual([p["id"] for p in entry["top_products"]], [self.product.id])
        self.assertEqual([o["id"] for o in entry["owner_breakdown"]], [self.owner.id])
        self.assertIn("MIXED-SELECTED-PALLET", entry["pallet_refs"])
        self.assertNotIn("MIXED-OTHER-PALLET", entry["pallet_refs"])
        tiles = {tile["key"]: tile for tile in result["tiles"]}
        self.assertEqual(tiles["Z__OTHER"]["fill_percent"], 0)
        self.assertEqual(tiles["Z__MIXED"]["fill_percent"], 25)

    def test_fill_state_label_present(self):
        """fill_state_label is a non-empty string."""
        result = self.MapService.get_map_data()
        for loc in result["locations"]:
            self.assertTrue(
                loc["fill_state_label"],
                msg=f"Empty fill_state_label for {loc['name']}",
            )

    def test_fill_percent_range(self):
        """fill_percent is between 0 and 100 inclusive."""
        result = self.MapService.get_map_data()
        for loc in result["locations"]:
            self.assertGreaterEqual(loc["fill_percent"], 0)
            self.assertLessEqual(loc["fill_percent"], 100)

    def test_top_products_list(self):
        """top_products is a list; each item has id, name, qty keys."""
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_b.id,
                "quantity": 5.0,
            }
        )
        result = self.MapService.get_map_data()
        loc_b_data = next(
            (loc for loc in result["locations"] if loc["id"] == self.loc_b.id), None
        )
        self.assertIsNotNone(loc_b_data)
        self.assertIsInstance(loc_b_data["top_products"], list)
        for p in loc_b_data["top_products"]:
            self.assertIn("id", p)
            self.assertIn("name", p)
            self.assertIn("qty", p)

    # ─── Tests for get_stock_owners ─────────────────────────────────────

    def test_get_stock_owners_empty_when_no_owned_stock(self):
        """Returns [] when no quants have an owner set."""
        # Ensure no owned quants exist for our test locations
        self.env["stock.quant"].search(
            [
                ("location_id", "in", [self.loc_a.id, self.loc_b.id]),
                ("owner_id", "!=", False),
            ]
        ).unlink()
        result = self.MapService.get_stock_owners()
        self.assertIsInstance(result, list)
        self.assertEqual(result, [])

    def test_get_stock_owners_returns_owners_with_stock(self):
        """Returns owners that hold stock; excludes company partners with no stock."""
        # Clean slate
        self.env["stock.quant"].search(
            [("location_id", "in", [self.loc_a.id, self.loc_b.id])]
        ).unlink()

        owner_a = self.env["res.partner"].create({"name": "Zebra Client"})
        owner_b = self.env["res.partner"].create({"name": "Alpha Client"})
        # company_no_stock: is_company=True but holds NO stock — must NOT appear
        self.env["res.partner"].create(
            {"name": "Silent Company", "is_company": True}
        )

        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_a.id,
                "quantity": 10.0,
                "owner_id": owner_a.id,
            }
        )
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_b.id,
                "quantity": 5.0,
                "owner_id": owner_b.id,
            }
        )

        result = self.MapService.get_stock_owners()
        returned_ids = [r["id"] for r in result]

        self.assertIn(owner_a.id, returned_ids, "Zebra Client must appear")
        self.assertIn(owner_b.id, returned_ids, "Alpha Client must appear")
        # Silent Company created above is never referenced by any quant.owner_id
        # — verify no purely-is_company partner without stock sneaks in
        stock_owner_ids = set(
            self.env["stock.quant"]
            .search([("owner_id", "!=", False), ("quantity", ">", 0)])
            .mapped("owner_id.id")
        )
        for rid in returned_ids:
            self.assertIn(
                rid,
                stock_owner_ids,
                f"Partner {rid} returned but holds no stock",
            )

    def test_get_stock_owners_sorted_by_display_name(self):
        """Result is sorted ascending by display_name."""
        self.env["stock.quant"].search(
            [("location_id", "in", [self.loc_a.id, self.loc_b.id])]
        ).unlink()

        owner_z = self.env["res.partner"].create({"name": "Zebra"})
        owner_a = self.env["res.partner"].create({"name": "Aardvark"})

        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_a.id,
                "quantity": 3.0,
                "owner_id": owner_z.id,
            }
        )
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_b.id,
                "quantity": 3.0,
                "owner_id": owner_a.id,
            }
        )

        result = self.MapService.get_stock_owners()
        names = [r["display_name"] for r in result]
        self.assertEqual(names, sorted(names), "Result must be sorted by display_name")

    def test_get_stock_owners_distinct(self):
        """Each owner appears only once even if they hold stock in multiple locations."""
        self.env["stock.quant"].search(
            [("location_id", "in", [self.loc_a.id, self.loc_b.id])]
        ).unlink()

        owner_dup = self.env["res.partner"].create({"name": "MultiLoc Client"})

        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_a.id,
                "quantity": 2.0,
                "owner_id": owner_dup.id,
            }
        )
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_b.id,
                "quantity": 4.0,
                "owner_id": owner_dup.id,
            }
        )

        result = self.MapService.get_stock_owners()
        returned_ids = [r["id"] for r in result]
        self.assertEqual(
            len([i for i in returned_ids if i == owner_dup.id]),
            1,
            "Duplicate owner must appear only once",
        )

    def test_get_stock_owners_non_company_with_stock_is_returned(self):
        """An individual partner (is_company=False) holding stock IS returned."""
        self.env["stock.quant"].search(
            [("location_id", "in", [self.loc_a.id])]
        ).unlink()

        individual = self.env["res.partner"].create(
            {"name": "Individual Owner", "is_company": False}
        )
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_a.id,
                "quantity": 1.0,
                "owner_id": individual.id,
            }
        )

        result = self.MapService.get_stock_owners()
        returned_ids = [r["id"] for r in result]
        self.assertIn(
            individual.id,
            returned_ids,
            "Individual (non-company) owner with stock must appear",
        )

    def test_get_stock_owners_result_shape(self):
        """Each item in result has 'id' (int) and 'display_name' (str) keys."""
        self.env["stock.quant"].search(
            [("location_id", "in", [self.loc_a.id])]
        ).unlink()

        owner = self.env["res.partner"].create({"name": "Shape Test Client"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": self.loc_a.id,
                "quantity": 1.0,
                "owner_id": owner.id,
            }
        )

        result = self.MapService.get_stock_owners()
        self.assertTrue(len(result) >= 1)
        for item in result:
            self.assertIn("id", item)
            self.assertIn("display_name", item)
            self.assertIsInstance(item["id"], int)
            self.assertIsInstance(item["display_name"], str)

    # ------------------------------------------------------------------
    # Seuil d'occupation, blocage, filtres, fiche
    # ------------------------------------------------------------------

    def _capped_location(self, name, slots, packages_inside=0):
        """Emplacement dont la categorie de stockage plafonne les places."""
        package_type = self.env["stock.package.type"].create(
            {"name": "Type %s" % name, "package_use": "disposable"}
        )
        category = self.env["stock.storage.category"].create(
            {"name": "Categorie %s" % name, "allow_new_product": "mixed"}
        )
        self.env["stock.storage.category.capacity"].create(
            {
                "storage_category_id": category.id,
                "package_type_id": package_type.id,
                "quantity": slots,
            }
        )
        location = self.env["stock.location"].create(
            {
                "name": name,
                "usage": "internal",
                "location_id": self.parent_loc.id,
                "corridor": "Z",
                "rack": name,
                "storage_category_id": category.id,
            }
        )
        for index in range(packages_inside):
            package = self.env["stock.package"].create(
                {"name": "PACK-%s-%s" % (name, index)}
            )
            self.env["stock.quant"].create(
                {
                    "product_id": self.product.id,
                    "location_id": location.id,
                    "package_id": package.id,
                    "quantity": 1.0,
                    "owner_id": self.owner.id,
                }
            )
        return location

    def _map_entry(self, location, **kwargs):
        result = self.MapService.get_map_data(**kwargs)
        for entry in result["locations"]:
            if entry["id"] == location.id:
                return entry
        return None

    def test_fill_percent_measures_real_occupancy(self):
        """Le taux vient des places reellement occupees, pas d'un etat discret."""
        location = self._capped_location("OCC", slots=4, packages_inside=1)
        entry = self._map_entry(location)
        self.assertEqual(entry["fill_percent"], 25)

    def test_partial_below_the_eighty_percent_threshold(self):
        """Sous 80 %, l'emplacement est orange -- « partiellement occupe »."""
        location = self._capped_location("PART", slots=4, packages_inside=3)
        entry = self._map_entry(location)
        self.assertEqual(entry["fill_percent"], 75)
        self.assertEqual(entry["fill_state"], "partial")

    def test_full_at_or_above_the_eighty_percent_threshold(self):
        """A 80 % et au-dela, l'emplacement est rouge : il n'accueillera plus rien."""
        location = self._capped_location("FULL", slots=5, packages_inside=4)
        entry = self._map_entry(location)
        self.assertEqual(entry["fill_percent"], 80)
        self.assertEqual(
            entry["fill_state"],
            "full",
            "Un emplacement rempli a 80 % annonce « partiel » enverrait le "
            "cariste deposer une palette qui ne rentre pas",
        )

    def test_blocked_location_is_grey_even_when_empty(self):
        """Gris = bloque ou en quarantaine, et le gris l'emporte sur le vert."""
        if "wms_inactive_reason" not in self.env["stock.location"]._fields:
            self.skipTest("wms_warehouse_plan absent de cette installation")
        location = self._capped_location("BLOQ", slots=4, packages_inside=0)
        location.wms_inactive_reason = "maintenance"
        entry = self._map_entry(location)
        self.assertEqual(entry["fill_state"], "blocked")
        self.assertTrue(entry["blocked"])
        self.assertTrue(
            entry["blocked_reason"],
            "Un gris muet n'apprend rien : le motif doit accompagner la couleur",
        )

    def test_quarantine_location_states_its_reason(self):
        """Une position de quarantaine dit pourquoi elle est grise."""
        if "wms_relay_kind" not in self.env["stock.location"]._fields:
            self.skipTest("wms_relay_zone absent de cette installation")
        # Enregistrement en mémoire : le motif ne lit que ses champs, et une
        # zone relais réelle exige une configuration hors de ce module.
        location = self.env["stock.location"].new(
            {"name": "QUAR", "usage": "internal", "wms_relay_kind": "quarantaine"}
        )
        self.assertEqual(
            self.env["wms.warehouse.map"]._wms_blocked_reason(location), "Quarantine"
        )

    def test_chamber_filter_narrows_the_grid(self):
        """Filtre de structure : la chambre retire les cellules des autres chambres."""
        if "wms_chamber_id" not in self.env["stock.location"]._fields:
            self.skipTest("wms_warehouse_plan absent de cette installation")
        chamber = self.env["stock.location"].create(
            {
                "name": "Chambre filtre",
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "CH-FILTRE",
                "wms_chamber_type": "storage",
                # Une chambre de stockage declare la position du mur : le
                # rangement en profondeur va de P01 au mur (INV-098).
                "wms_wall_position": 3,
                # La chambre porte obligatoirement sa categorie ONSSA : c'est
                # elle que le moteur de proposition interroge.
                **_wms_chamber_category_vals(self.env),
            }
        )
        inside = self._capped_location("CHIN", slots=2)
        # Rattacher un emplacement a une chambre impose sa position en
        # profondeur : elle part de P01, cote couloir (INV-098).
        # Appartenir à une chambre, c'est être dessous : on déplace, on
        # n'écrit plus un champ (tâche 004).
        inside.write({"location_id": chamber.id, "wms_depth_position": 1})
        self.assertIsNotNone(self._map_entry(inside, chamber_id=chamber.id))
        self.assertIsNone(
            self._map_entry(self.loc_a, chamber_id=chamber.id),
            "Un emplacement d'une autre chambre ne doit plus figurer au plan",
        )

    def test_zone_filter_narrows_the_grid(self):
        """Filtre de structure : la zone retire les cellules des autres zones."""
        if "zone_location_id" not in self.env["stock.location"]._fields:
            self.skipTest("stock_location_zone absent de cette installation")
        self.parent_loc.is_zone = True
        inside = self._capped_location("ZONEIN", slots=2)
        self.assertIsNotNone(
            self._map_entry(inside, zone_id=self.parent_loc.id),
            "L'emplacement de la zone demandee doit rester au plan",
        )

    def _level_location(self, name, level, slots=4, packages_inside=0):
        """Une position du rayonnage « LV », au niveau demandé."""
        location = self._capped_location(
            name, slots=slots, packages_inside=packages_inside
        )
        location.write({"rack": "LV", "level": level})
        return location

    def _level_tile(self, **kwargs):
        tiles = [
            tile
            for tile in self.MapService.get_map_data(**kwargs)["tiles"]
            if tile["rack"] == "LV"
        ]
        self.assertEqual(len(tiles), 1, "Un seul rayonnage LV au plan")
        return tiles[0]

    def test_level_filter_keeps_only_that_level(self):
        """Filtre de structure : le niveau retire les positions des autres niveaux."""
        low = self._level_location("LVA", "10", slots=4, packages_inside=1)
        high = self._level_location("LVB", "20", slots=5, packages_inside=4)
        self.assertIsNotNone(self._map_entry(low, level="10"))
        self.assertIsNone(
            self._map_entry(high, level="10"),
            "Une position d'un autre niveau ne doit plus figurer au plan",
        )
        # Sans filtre, les deux niveaux restent au plan.
        self.assertIsNotNone(self._map_entry(high))

    def test_level_filter_computes_the_tile_on_the_kept_positions(self):
        """Le taux de la case ne porte que sur les positions gardées."""
        self._level_location("LVA", "10", slots=4, packages_inside=1)  # 25 %
        self._level_location("LVB", "20", slots=5, packages_inside=4)  # 80 %
        tile = self._level_tile(level="10")
        self.assertEqual(tile["position_count"], 1)
        self.assertEqual(tile["fill_percent"], 25)
        self.assertNotEqual(self._level_tile()["fill_percent"], 25)

    def test_level_filter_still_leaves_blocked_positions_out_of_the_rate(self):
        """Une position bloquée du niveau gardé ne fait pas baisser le taux."""
        self._level_location("LVA", "10", slots=4, packages_inside=1)
        self.env["stock.location"].create(
            {
                "name": "LVBLOCK",
                "usage": "internal",
                "location_id": self.parent_loc.id,
                "corridor": "Z",
                "rack": "LV",
                "level": "10",
                "wms_inactive_reason": "maintenance",
            }
        )
        tile = self._level_tile(level="10")
        self.assertEqual(tile["position_count"], 2)
        self.assertEqual(tile["fill_percent"], 25)

    def test_level_filter_combines_with_owner_and_zone(self):
        """Le niveau se combine avec les filtres de contenu et de structure."""
        low = self._level_location("LVA", "10", slots=4, packages_inside=1)
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": low.id,
                "quantity": 3.0,
                "owner_id": self.owner.id,
            }
        )
        entry = self._map_entry(low, level="10", owner_id=self.owner.id)
        self.assertIsNotNone(entry)
        self.assertGreaterEqual(entry["quant_count"], 1)
        self.assertIsNone(self._map_entry(low, level="20", owner_id=self.owner.id))
        if "zone_location_id" in self.env["stock.location"]._fields:
            self.parent_loc.is_zone = True
            self.assertIsNotNone(
                self._map_entry(low, level="10", zone_id=self.parent_loc.id)
            )
            self.assertIsNone(
                self._map_entry(low, level="20", zone_id=self.parent_loc.id)
            )

    def test_filters_list_the_levels_in_natural_order(self):
        """« 2 » vient avant « 10 », et un emplacement sans niveau n'en propose pas."""
        self._level_location("LVA", "10")
        self._level_location("LVB", "2")
        levels = self.MapService.get_map_filters()["levels"]
        self.assertEqual([lvl for lvl in levels if lvl in ("2", "10")], ["2", "10"])
        self.assertNotIn("", levels)

    def _zone_with(self, name, *specs):
        """Une zone neuve portant des positions ``(nom, places, palettes[, niveau])``."""
        zone = self.env["stock.location"].create(
            {
                "name": name,
                "usage": "internal",
                "location_id": self.warehouse.lot_stock_id.location_id.id,
                "is_zone": True,
            }
        )
        for spec in specs:
            location = self._capped_location(spec[0], slots=spec[1], packages_inside=spec[2])
            location.write({"location_id": zone.id})
            if len(spec) > 3:
                location.write({"level": spec[3]})
        return zone

    def _zone_bars(self, **kwargs):
        meta = self.MapService.get_map_data(**kwargs)["meta"]
        return meta["zone_fill"]

    def test_zone_bars_give_the_mean_fill_of_each_zone(self):
        """Une barre par zone : le taux moyen de ses positions, plus « toutes »."""
        if "zone_location_id" not in self.env["stock.location"]._fields:
            self.skipTest("stock_location_zone absent de cette installation")
        zone_a = self._zone_with("ZBAR-A", ("ZA1", 4, 1), ("ZA2", 4, 3))  # 25 %, 75 %
        zone_b = self._zone_with("ZBAR-B", ("ZB1", 4, 4))  # 100 %
        bars = {bar["id"]: bar for bar in self._zone_bars()["zones"]}
        self.assertEqual(bars[zone_a.id]["fill_percent"], 50)
        self.assertEqual(bars[zone_a.id]["position_count"], 2)
        self.assertEqual(bars[zone_a.id]["name"], zone_a.display_name)
        self.assertEqual(bars[zone_b.id]["fill_percent"], 100)
        self.assertEqual(bars[zone_b.id]["fill_state"], "full")
        only_a = self._zone_bars(zone_id=zone_a.id)
        self.assertEqual([bar["id"] for bar in only_a["zones"]], [zone_a.id])
        self.assertEqual(only_a["all"]["fill_percent"], 50)

    def test_zone_bars_carry_the_short_name_beside_the_full_path(self):
        """Le nom court de la zone sert à l'affichage, le chemin complet à l'infobulle."""
        if "zone_location_id" not in self.env["stock.location"]._fields:
            self.skipTest("stock_location_zone absent de cette installation")
        zone = self._zone_with("ZBAR-S", ("ZS1", 4, 1))
        bar = self._zone_bars(zone_id=zone.id)["zones"][0]
        self.assertEqual(bar["short_name"], "ZBAR-S")
        self.assertEqual(bar["name"], zone.display_name)
        self.assertNotEqual(bar["name"], bar["short_name"])

    def test_zone_bars_leave_blocked_positions_out(self):
        """Comme pour les cases : une position bloquée ne fait pas baisser le taux."""
        if "zone_location_id" not in self.env["stock.location"]._fields:
            self.skipTest("stock_location_zone absent de cette installation")
        zone = self._zone_with("ZBAR-C", ("ZC1", 4, 1))  # 25 %
        blocked = self._capped_location("ZC2", slots=4)
        blocked.write({"location_id": zone.id, "wms_inactive_reason": "maintenance"})
        bar = self._zone_bars(zone_id=zone.id)["zones"][0]
        self.assertEqual(bar["position_count"], 2)
        self.assertEqual(bar["fill_percent"], 25)

    def test_zone_bars_follow_the_level_filter(self):
        """Les barres se calculent sur les positions gardées par les filtres."""
        if "zone_location_id" not in self.env["stock.location"]._fields:
            self.skipTest("stock_location_zone absent de cette installation")
        zone = self._zone_with("ZBAR-D", ("ZD1", 4, 1, "10"), ("ZD2", 4, 3, "20"))
        both = self._zone_bars(zone_id=zone.id)
        self.assertEqual(both["zones"][0]["fill_percent"], 50)
        level_10 = self._zone_bars(zone_id=zone.id, level="10")
        self.assertEqual(level_10["zones"][0]["fill_percent"], 25)
        self.assertEqual(level_10["all"]["fill_percent"], 25)

    def test_zone_bar_of_blocked_positions_stays_blocked(self):
        """Une zone entièrement bloquée reste grise, sans taux."""
        if "zone_location_id" not in self.env["stock.location"]._fields:
            self.skipTest("stock_location_zone absent de cette installation")
        zone = self._zone_with("ZBAR-E")
        blocked = self._capped_location("ZE1", slots=4)
        blocked.write({"location_id": zone.id, "wms_inactive_reason": "maintenance"})
        bar = self._zone_bars(zone_id=zone.id)["zones"][0]
        self.assertEqual(bar["fill_state"], "blocked")
        self.assertIsNone(bar["fill_percent"])
        self.assertEqual(self._zone_bars(zone_id=zone.id)["all"]["fill_state"], "blocked")

    def test_zone_bar_of_unknown_positions_stays_unknown(self):
        """Une zone sans position vérifiée ne s'annonce pas vide."""
        # Une position « inconnue » (ni plafond ni état connus) ne se fabrique pas
        # avec les champs de la base : on éprouve la règle sur les positions.
        bar_of = self.MapService._wms_fill_bar
        unknown = {"fill_state": "unknown", "fill_percent": 0}
        known = {"fill_state": "partial", "fill_percent": 50}
        only_unknown = bar_of([unknown, unknown])
        self.assertEqual(only_unknown["fill_state"], "unknown")
        self.assertIsNone(only_unknown["fill_percent"])
        # Comme pour une case : une position inconnue compte pour 0 %.
        mixed = bar_of([unknown, known])
        self.assertEqual(mixed["fill_percent"], 25)
        self.assertEqual(mixed["fill_state"], "partial")
        self.assertEqual(mixed["position_count"], 2)

    def test_zone_bar_is_full_only_when_every_available_position_is_full(self):
        """Même règle que les cases : une place libre empêche « pleine »."""
        full = {"fill_state": "full", "fill_percent": 100}
        empty = {"fill_state": "empty", "fill_percent": 0}
        bar = self.MapService._wms_fill_bar([full] * 5 + [empty])
        self.assertEqual(bar["fill_percent"], 83)
        self.assertEqual(bar["fill_state"], "partial")
        self.assertEqual(self.MapService._wms_fill_bar([full] * 2)["fill_state"], "full")

    def test_all_zones_bar_ignores_positions_outside_every_zone(self):
        """« Toutes les zones » ne compte que les positions rangées dans une zone."""
        if "zone_location_id" not in self.env["stock.location"]._fields:
            self.skipTest("stock_location_zone absent de cette installation")
        self._zone_with("ZBAR-G", ("ZG1", 4, 1, "zl"))  # 25 %
        outside = self._capped_location("ZG2", slots=4, packages_inside=4)  # 100 %
        outside.write({"level": "zl"})
        bars = self._zone_bars(level="zl")
        self.assertEqual(bars["all"]["fill_percent"], 25)
        self.assertEqual(len(bars["zones"]), 1)

    def test_zone_bars_are_empty_when_nothing_matches(self):
        """Aucune position gardée : pas de barre « toutes », pas de zone."""
        bars = self._zone_bars(level="no-such-level")
        self.assertIsNone(bars["all"])
        self.assertEqual(bars["zones"], [])

    def _aged_location(self, name, *days):
        """Une position portant un quant par âge donné, en jours."""
        location = self._capped_location(name, slots=4)
        for age in days:
            self.env["stock.quant"].create(
                {
                    "product_id": self.product.id,
                    "location_id": location.id,
                    "quantity": 1.0,
                    "in_date": fields.Datetime.now() - timedelta(days=age),
                }
            )
        return location

    def test_stock_age_is_that_of_the_oldest_stock(self):
        """L'âge d'une position est celui de son stock le plus ancien."""
        fresh = self._aged_location("AGEA", 10)
        aging = self._aged_location("AGEB", 40)
        old = self._aged_location("AGEC", 120)
        mixed = self._aged_location("AGED", 5, 100)
        empty = self._aged_location("AGEE")
        self.assertEqual(self._map_entry(fresh)["age_state"], "fresh")
        self.assertEqual(self._map_entry(aging)["age_state"], "aging")
        self.assertEqual(self._map_entry(old)["age_state"], "old")
        self.assertEqual(self._map_entry(mixed)["age_state"], "old")
        self.assertEqual(self._map_entry(mixed)["age_days"], 100)
        self.assertEqual(self._map_entry(empty)["age_state"], "none")
        self.assertIsNone(self._map_entry(empty)["age_days"])

    def test_stock_age_thresholds_come_from_one_overridable_method(self):
        """Les seuils (30 et 90 jours) viennent d'une seule méthode."""
        self.assertEqual(self.MapService._wms_age_thresholds(), (30, 90))
        location = self._aged_location("AGEF", 10)
        with patch.object(
            type(self.MapService), "_wms_age_thresholds", return_value=(5, 15)
        ):
            self.assertEqual(self._map_entry(location)["age_state"], "aging")
            legend = self.MapService.get_map_data()["meta"]["age_legend"]
        self.assertIn("5", legend[0]["label"])

    def test_tile_and_positions_carry_the_age(self):
        """La case prend sa position la plus ancienne, chaque position son âge."""
        young = self._aged_location("AGEG", 10)
        older = self._aged_location("AGEH", 100)
        young.write({"rack": "AG"})
        older.write({"rack": "AG"})
        tile = next(
            t for t in self.MapService.get_map_data()["tiles"] if t["rack"] == "AG"
        )
        self.assertEqual(tile["age_state"], "old")
        ages = {p["location_id"]: p["age_state"] for p in tile["positions"]}
        self.assertEqual(ages, {young.id: "fresh", older.id: "old"})

    def test_tile_age_counts_the_stock_of_blocked_positions(self):
        """Un vieux stock dans une position bloquée vieillit tout de même la case."""
        fresh = self._aged_location("AGEI", 10)
        stuck = self._aged_location("AGEJ", 120)
        fresh.write({"rack": "AB"})
        stuck.write({"rack": "AB", "wms_inactive_reason": "maintenance"})
        tile = next(
            t for t in self.MapService.get_map_data()["tiles"] if t["rack"] == "AB"
        )
        self.assertEqual(tile["age_state"], "old")

    def test_age_legend_lists_the_four_states(self):
        """La légende nomme les quatre états, seuils compris."""
        legend = self.MapService.get_map_data()["meta"]["age_legend"]
        self.assertEqual(
            [item["state"] for item in legend], ["fresh", "aging", "old", "none"]
        )
        self.assertIn("30", legend[0]["label"])
        self.assertIn("90", legend[2]["label"])

    def test_product_category_filter_marks_matching_cells(self):
        """Filtre de contenu : la categorie signale les cellules, sans vider le plan."""
        location = self._capped_location("CATEG", slots=2, packages_inside=1)
        other_category = self.env["product.category"].create(
            {"name": "Categorie absente du stock"}
        )
        entry = self._map_entry(
            location, product_category_id=self.product.categ_id.id
        )
        self.assertTrue(entry["has_category_stock"])
        entry_other = self._map_entry(
            location, product_category_id=other_category.id
        )
        self.assertIsNotNone(
            entry_other,
            "Un filtre de contenu ne doit jamais faire disparaitre la cellule",
        )
        self.assertFalse(entry_other["has_category_stock"])

    def test_pallet_reference_travels_to_the_map(self):
        """La recherche accepte « reference produit ou ID palette »."""
        location = self._capped_location("PALREF", slots=2, packages_inside=1)
        entry = self._map_entry(location)
        self.assertTrue(
            entry["pallet_refs"],
            "Sans identifiant de palette cote serveur, la recherche par "
            "etiquette ne peut rien surligner",
        )
        self.assertIn("PACK-PALREF-0", entry["pallet_refs"])

    def test_product_row_carries_entry_date(self):
        """La fiche detaillee porte la date d'entree."""
        location = self._capped_location("DATES", slots=2, packages_inside=1)
        entry = self._map_entry(location)
        self.assertTrue(entry["top_products"])
        self.assertTrue(
            entry["top_products"][0]["in_date"],
            "La date d'entree est exigee sur la fiche detaillee",
        )
        self.assertIn("expiry", entry["top_products"][0])

    def test_location_sheet_lists_the_stock_in_place(self):
        """La fiche imprimee doit dire ce que l'emplacement contient."""
        location = self._capped_location("FICHE", slots=2, packages_inside=1)
        lines = self.MapService.get_location_sheet_data(location.id)
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line["owner"], self.owner.display_name)
        self.assertEqual(line["package"], "PACK-FICHE-0")
        self.assertTrue(line["in_date"])

    def test_location_sheet_renders_as_a_document(self):
        """« Export PDF de la fiche de localisation »."""
        location = self._capped_location("PDF", slots=2, packages_inside=1)
        action = self.MapService.action_print_location_sheet(location.id)
        self.assertEqual(action["type"], "ir.actions.report")
        html = self.env["ir.actions.report"]._render_qweb_html(
            "wms_warehouse_2d.report_wms_location_sheet", [location.id]
        )[0]
        self.assertIn(b"Fiche de localisation", html)
        self.assertIn(b"PACK-PDF-0", html)

    def test_french_user_reads_dates_quantities_and_states_in_french(self):
        """Un utilisateur francophone ne lit ni date ISO, ni « 1.0 », ni « Partial »."""
        self.env["res.lang"]._activate_lang("fr_FR")
        # La porte de test installe une base en anglais seul : les termes du
        # module (gabarit de la fiche imprimée compris) sont chargés ici.
        self.env["ir.module.module"]._load_module_terms(
            ["wms_warehouse_2d"], ["fr_FR"], overwrite=True
        )
        location = self._capped_location("FRDISP", slots=2)
        package = self.env["stock.package"].create({"name": "PACK-FRDISP"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "package_id": package.id,
                "quantity": 1.0,
                "owner_id": self.owner.id,
                "in_date": "2026-10-19 10:00:00",
            }
        )
        french = self.MapService.with_context(lang="fr_FR", tz="UTC")
        result = french.get_map_data()
        entry = next(e for e in result["locations"] if e["id"] == location.id)
        tile = next(t for t in result["tiles"] if location.id in t["location_ids"])
        product = entry["top_products"][0]
        owner = entry["owner_breakdown"][0]

        self.assertEqual(entry["fill_state"], "partial")
        self.assertEqual(entry["fill_state_label"], "Partiel")
        self.assertEqual(tile["fill_state_label"], "Partiel")
        self.assertEqual(product["in_date"], "19/10/2026")
        self.assertRegex(product["qty_display"], r"^1(,0+)?$")
        self.assertRegex(owner["qty_display"], r"^1(,0+)?$")
        self.assertEqual(product["qty"], 1.0, "la quantite brute sert aux filtres")

        line = french.get_location_sheet_data(location.id)[0]
        self.assertEqual(line["in_date"], "19/10/2026")
        html = (
            self.env["ir.actions.report"]
            .with_context(lang="fr_FR", tz="UTC")
            ._render_qweb_html(
                "wms_warehouse_2d.report_wms_location_sheet", [location.id]
            )[0]
            .decode()
        )
        self.assertIn("19/10/2026", html)
        self.assertNotIn("2026-10-19", html)

    def test_french_tile_label_keeps_the_space_before_percent(self):
        """« 100 % » sur la case en français, clé du catalogue = texte du code.

        Le libellé de la case est traduit côté navigateur
        (`cellAriaLabel`, `_t("%(name)s, %(fill)s%")`) : le client reçoit les
        traductions telles qu'Odoo les lit dans le fr.po du module. Une entrée
        restée sur l'ancien texte (« %% ») ne correspond à aucune clé, et la
        case affiche « 100% » sans l'espace français.
        """
        messages = {
            message["id"]: message["string"]
            for message in code_translations.get_web_translations(
                "wms_warehouse_2d", "fr_FR"
            )["messages"]
        }
        self.assertEqual(
            messages.get("%(name)s, %(fill)s%"), "%(name)s, %(fill)s %"
        )
        self.assertNotIn(
            "%(name)s, %(fill)s%%",
            messages,
            "l'ancien texte du libellé n'est plus dans le code : son entrée est morte",
        )

    def test_french_quarantine_label_reaches_the_server(self):
        """« Quarantaine » sur la case d'une zone de quarantaine, en français.

        Le libellé vient du serveur (`self.env._("Quarantine")` dans
        wms_warehouse_map.py) : Odoo ne sert au Python que les entrées du fr.po
        marquées « odoo-python » (odoo/tools/translate.py,
        `_load_python_translations`). Marquée « odoo-javascript » seulement, la
        traduction reste lettre morte et la case affiche « Quarantine ».
        """
        translations = code_translations.get_python_translations(
            "wms_warehouse_2d", "fr_FR"
        )
        self.assertEqual(translations.get("Quarantine"), "Quarantaine")

    def test_stock_outside_packages_never_shows_as_empty(self):
        """Un emplacement plafonne mais rempli hors colis ne doit pas verdir.

        Le decompte en places ne compte que des colis : du stock en vrac
        donnerait zero place occupee, donc une cellule verte annoncant une
        place libre sur un emplacement qui porte de la marchandise.
        """
        location = self._capped_location("VRAC", slots=4, packages_inside=0)
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "quantity": 12.0,
                "owner_id": self.owner.id,
            }
        )
        entry = self._map_entry(location)
        self.assertNotEqual(
            entry["fill_state"],
            "empty",
            "Un emplacement qui porte du stock ne doit jamais s'afficher vide",
        )

    def test_location_without_known_capacity_stays_unknown(self):
        """Sans plafond ni etat de remplissage, la cellule reste grise clair.

        L'afficher verte reviendrait a annoncer une place libre que personne
        n'a verifiee.
        """
        bucket = self.MapService._wms_fill_bucket(
            0, False, False, capacity_known=False
        )
        self.assertEqual(bucket, "unknown")

    # ------------------------------------------------------------------
    # Case du plan : un rayonnage, plusieurs positions
    # ------------------------------------------------------------------

    def _rack_positions(self, rack, count):
        """Positions d'un même rayonnage, sans plafond déclaré (cas de la démo)."""
        return self.env["stock.location"].create(
            [
                {
                    "name": "%s-P%02d" % (rack, index),
                    "usage": "internal",
                    "location_id": self.parent_loc.id,
                    "corridor": "T",
                    "rack": rack,
                }
                for index in range(1, count + 1)
            ]
        )

    def _put_pallet(self, location):
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": location.id,
                "package_id": self.env["stock.package"]
                .create({"name": "PACK-%s" % location.name})
                .id,
                "quantity": 1.0,
                "owner_id": self.owner.id,
            }
        )

    def _tile(self, rack):
        result = self.MapService.get_map_data()
        tiles = [tile for tile in result["tiles"] if tile["key"] == "T__%s" % rack]
        self.assertEqual(len(tiles), 1, "une seule case par allée × rayonnage")
        return tiles[0]

    def test_tile_with_one_pallet_among_free_positions_is_not_full(self):
        """Une palette sur une position ne remplit pas tout le rayonnage.

        Le plan montrait la position la plus pleine de la case : une palette
        posée sur une des quatre positions affichait « Complet 100 % ».
        """
        positions = self._rack_positions("R90", 4)
        self._put_pallet(positions[0])
        self.assertEqual(
            self._map_entry(positions[0])["fill_state"],
            "full",
            "la position occupée reste pleine pour elle-même",
        )
        tile = self._tile("R90")
        self.assertEqual(tile["fill_state"], "partial")
        self.assertEqual(tile["fill_percent"], 25)
        self.assertEqual(tile["position_count"], 4)
        self.assertEqual(tile["full_count"], 1)
        self.assertEqual(sorted(tile["location_ids"]), sorted(positions.ids))

    def test_tile_is_full_when_every_position_is_full(self):
        positions = self._rack_positions("R91", 2)
        for position in positions:
            self._put_pallet(position)
        tile = self._tile("R91")
        self.assertEqual(tile["fill_state"], "full")
        self.assertEqual(tile["fill_percent"], 100)

    def test_tile_bucket_over_its_positions(self):
        """Couleur de la case selon le mélange des états de ses positions."""
        bucket = self.MapService._wms_tile_fill_bucket
        self.assertEqual(bucket(["full", "full"]), "full")
        self.assertEqual(bucket(["full", "blocked"]), "full")
        self.assertEqual(bucket(["empty", "empty"]), "empty")
        self.assertEqual(bucket(["full", "empty"]), "partial")
        self.assertEqual(bucket(["partial", "unknown"]), "partial")
        self.assertEqual(bucket(["blocked", "blocked"]), "blocked")
        self.assertEqual(
            bucket(["full", "unknown"]),
            "unknown",
            "une position inconnue empêche d'annoncer le rayonnage complet",
        )
        self.assertEqual(
            bucket(["empty", "unknown"]),
            "unknown",
            "une position inconnue empêche d'annoncer le rayonnage vide",
        )

    # ------------------------------------------------------------------
    # Une case par position, dans le bloc de son rayonnage
    # ------------------------------------------------------------------

    def _rack_grid(self, rack, levels, depths, skip=()):
        """Positions d'un rayonnage repérées par niveau et profondeur.

        Une profondeur n'existe que dans une chambre : les positions sont
        rangées sous une chambre dont le mur est la dernière profondeur.
        """
        chamber = self.env["stock.location"].create(
            {
                "name": "Chambre %s" % rack,
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "CH-%s" % rack,
                "wms_chamber_type": "storage",
                "wms_wall_position": depths,
                **_wms_chamber_category_vals(self.env),
            }
        )
        return self.env["stock.location"].create(
            [
                {
                    "name": "%s-E%d-P%02d" % (rack, level, depth),
                    "usage": "internal",
                    "location_id": chamber.id,
                    "corridor": "T",
                    "rack": rack,
                    "level": "E%d" % level,
                    "wms_depth_position": depth,
                }
                for level in range(1, levels + 1)
                for depth in range(1, depths + 1)
                if (level, depth) not in skip
            ]
        )

    def _position_tiles(self, rack):
        """Cases des positions du rayonnage, indexées par emplacement."""
        tile = self._tile(rack)
        return tile, {
            position["location_id"]: position
            for position in tile.get("positions", [])
        }

    def test_each_position_is_a_tile_coloured_by_its_own_state(self):
        """Décision du 28/10 : une case par position, à la couleur de son état.

        Le plan regroupait les positions d'un rayonnage dans une seule case :
        l'état d'une position ne se lisait qu'au clic, dans la fenêtre de
        détail.
        """
        positions = self._rack_grid("R93", levels=2, depths=2)
        self._put_pallet(positions[0])
        entries = {
            entry["id"]: entry for entry in self.MapService.get_map_data()["locations"]
        }
        tile, by_location = self._position_tiles("R93")
        self.assertEqual(
            sorted(by_location),
            sorted(positions.ids),
            "chaque position du rayonnage doit avoir sa propre case",
        )
        for position in positions:
            self.assertEqual(
                by_location[position.id]["fill_state"],
                entries[position.id]["fill_state"],
                "la case de %s doit porter l'état de cette seule position"
                % position.name,
            )
        self.assertEqual(by_location[positions[0].id]["fill_state"], "full")
        self.assertEqual(
            {by_location[p.id]["fill_state"] for p in positions[1:]}, {"empty"}
        )
        self.assertEqual(
            tile["fill_state"],
            "partial",
            "le rayonnage garde sa propre case, à l'état de l'ensemble",
        )

    def test_rack_block_lays_positions_out_by_level_and_depth(self):
        """Le rayonnage reste un bloc : un niveau par colonne, une profondeur par ligne.

        Une position absente laisse sa place vide : aucune autre ne la prend,
        sans quoi P03 se lirait à la hauteur de P02.
        """
        positions = self._rack_grid("R95", levels=2, depths=3, skip={(2, 2)})
        tile, by_location = self._position_tiles("R95")
        self.assertEqual(tile.get("levels"), ["E1", "E2"])
        self.assertEqual(tile.get("depth_count"), 3)
        for position in positions:
            level = int(position.level[1:])
            self.assertEqual(
                (
                    by_location[position.id]["level_index"],
                    by_location[position.id]["depth_index"],
                ),
                (level - 1, position.wms_depth_position - 1),
                "%s mal placée dans son rayonnage" % position.name,
            )

    def test_a_position_without_depth_leaves_the_others_on_their_depth(self):
        """Une position sans profondeur ne déplace pas les autres de leur ligne.

        Elle prend une ligne après la plus profonde du rayonnage : P03 reste
        sur la troisième ligne, même quand P02 manque.
        """
        placed = self._rack_grid(
            "R96", levels=2, depths=3, skip={(1, 1), (1, 2), (1, 3), (2, 2)}
        )
        loose = self.env["stock.location"].create(
            {
                "name": "R96-E1",
                "usage": "internal",
                "location_id": placed[0].location_id.id,
                "corridor": "T",
                "rack": "R96",
                "level": "E1",
            }
        )
        tile, by_location = self._position_tiles("R96")
        for position in placed:
            self.assertEqual(
                by_location[position.id]["depth_index"],
                position.wms_depth_position - 1,
                "%s a quitté la ligne de sa profondeur" % position.name,
            )
        self.assertEqual(by_location[loose.id]["depth_index"], 3)
        self.assertEqual(tile["depth_count"], 4)

    def test_positions_without_level_or_depth_each_keep_a_tile(self):
        """Sans niveau ni profondeur, les positions ne s'empilent pas sur une case."""
        positions = self._rack_positions("R94", 3)
        tile, by_location = self._position_tiles("R94")
        self.assertEqual(sorted(by_location), sorted(positions.ids))
        slots = {
            (position["level_index"], position["depth_index"])
            for position in by_location.values()
        }
        self.assertEqual(len(slots), 3, "deux positions sur la même case")
        self.assertEqual(tile.get("depth_count"), 3)

    # ------------------------------------------------------------------
    # TASK-032 -- distinguer grille vide "rien de configure" de
    # grille vide "rien ne correspond au filtre"
    # ------------------------------------------------------------------

    def test_empty_grid_flags_not_configured_when_nothing_positioned_anywhere(self):
        """Aucun emplacement positionne, ou que ce soit : "not_configured"."""
        # loc_a/loc_b (et tout autre emplacement positionne) doivent
        # disparaitre du domaine pour simuler un entrepot vierge.
        self.env["stock.location"].search(
            self.MapService._wms_location_domain()
        ).write({"corridor": False, "rack": False})
        result = self.MapService.get_map_data()
        self.assertEqual(result["meta"]["total"], 0)
        self.assertEqual(result["meta"].get("empty_reason"), "not_configured")

    def test_empty_grid_flags_no_match_when_the_filter_excludes_everything(self):
        """Des cellules existent ailleurs : le filtre en cours n'en garde aucune."""
        if "wms_chamber_id" not in self.env["stock.location"]._fields:
            self.skipTest("wms_warehouse_plan absent de cette installation")
        empty_chamber = self.env["stock.location"].create(
            {
                "name": "Chambre vide TASK-032",
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "CH-TASK032",
                "wms_chamber_type": "storage",
                "wms_wall_position": 3,
                **_wms_chamber_category_vals(self.env),
            }
        )
        # loc_a/loc_b restent positionnes ailleurs dans l'entrepot : la
        # grille non filtree n'est pas vide.
        result = self.MapService.get_map_data(chamber_id=empty_chamber.id)
        self.assertEqual(result["meta"]["total"], 0)
        self.assertEqual(result["meta"].get("empty_reason"), "no_match")

    def test_non_empty_grid_carries_no_empty_reason(self):
        """La cle n'existe pas quand la grille porte des cellules."""
        result = self.MapService.get_map_data()
        self.assertNotIn("empty_reason", result["meta"])

    def test_not_configured_is_scoped_to_the_requested_warehouse(self):
        """Un entrepot B vierge ne doit pas heriter du statut d'un A configure.

        loc_a/loc_b restent positionnes dans l'entrepot par defaut (A) :
        le systeme dans son ensemble n'est pas vide, seul B doit l'etre.
        Sans le filtrage par warehouse_id dans
        _wms_has_any_configured_location, B recevait a tort "no_match" au
        seul motif qu'A, ailleurs, est configure.
        """
        warehouse_b = self.env["stock.warehouse"].create(
            {"name": "Entrepot B TASK-032", "code": "WHB032"}
        )
        result_b = self.MapService.get_map_data(warehouse_id=warehouse_b.id)
        self.assertEqual(result_b["meta"]["total"], 0)
        self.assertEqual(result_b["meta"].get("empty_reason"), "not_configured")

        # Un filtre de structure trop etroit dans l'entrepot configure (A)
        # reste "no_match" : passer warehouse_id ne doit pas le faire
        # basculer a tort en "not_configured".
        if "wms_chamber_id" not in self.env["stock.location"]._fields:
            self.skipTest("wms_warehouse_plan absent de cette installation")
        empty_chamber = self.env["stock.location"].create(
            {
                "name": "Chambre vide TASK-032-A",
                "usage": "internal",
                "location_id": self.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "CH-TASK032A",
                "wms_chamber_type": "storage",
                "wms_wall_position": 3,
                **_wms_chamber_category_vals(self.env),
            }
        )
        result_a = self.MapService.get_map_data(
            warehouse_id=self.warehouse.id, chamber_id=empty_chamber.id
        )
        self.assertEqual(result_a["meta"]["total"], 0)
        self.assertEqual(result_a["meta"].get("empty_reason"), "no_match")
