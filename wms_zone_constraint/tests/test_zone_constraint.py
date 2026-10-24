# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged


# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestZoneConstraint(TransactionCase):
    """Unit tests for wms_zone_constraint.

    AC-1: incompatible categories -> ValidationError raised
    AC-2: product moved to zone with no category -> no error
    AC-3: non-storable product with no category moved anywhere -> no error
    AC-4: fish product to plain (non-zone) location -> no error
    AC-5: inactive zone category bypasses constraint
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Zone storage categories
        cls.cat_produce = cls.env["wms.zone.category"].create(
            {"name": "fresh_produce"}
        )
        cls.cat_fish = cls.env["wms.zone.category"].create({"name": "fish"})
        # Declare incompatibility: fish products -> fresh_produce zones blocked
        cls.cat_produce.incompatible_category_ids = cls.cat_fish

        # Warehouse / locations
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.loc_root = warehouse.lot_stock_id

        # Zone location (is_zone = True, from stock_location_zone)
        cls.loc_zone_produce = cls.env["stock.location"].create(
            {
                "name": "Zone Produce",
                "location_id": cls.loc_root.location_id.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": cls.cat_produce.id,
            }
        )
        # Zone location with NO category
        cls.loc_zone_no_cat = cls.env["stock.location"].create(
            {
                "name": "Zone No Category",
                "location_id": cls.loc_root.location_id.id,
                "usage": "internal",
                "is_zone": True,
            }
        )
        # Non-zone destination (plain internal location)
        cls.loc_plain = cls.env["stock.location"].create(
            {
                "name": "Plain Internal",
                "location_id": cls.loc_root.location_id.id,
                "usage": "internal",
            }
        )

        # Products — create via product.template (wms_zone_category_id is a template field)
        uom_unit = cls.env.ref("uom.product_uom_unit")
        tmpl_fish = cls.env["product.template"].create(
            {
                "name": "Fish Product",
                "type": "consu",
                "uom_id": uom_unit.id,
                "wms_zone_category_id": cls.cat_fish.id,
            }
        )
        cls.product_fish = tmpl_fish.product_variant_id

        tmpl_no_cat = cls.env["product.template"].create(
            {
                "name": "Uncategorised Product",
                "type": "consu",
                "uom_id": uom_unit.id,
            }
        )
        cls.product_no_cat = tmpl_no_cat.product_variant_id

    def _make_move(self, product, dest):
        """Create a stock.move; constraint fires at create time."""
        return self.env["stock.move"].create(
            {
                "product_id": product.id,
                "product_uom_qty": 1.0,
                "uom_id": product.uom_id.id,
                "location_id": self.loc_root.id,
                "location_dest_id": dest.id,
            }
        )

    def test_ac1_incompatible_raises(self):
        """Fish product -> fresh_produce zone must raise ValidationError."""
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)

    def test_ac2_zone_no_category_passes(self):
        """Fish product -> zone with no category must pass."""
        move = self._make_move(self.product_fish, self.loc_zone_no_cat)
        self.assertTrue(move)

    def test_ac3_product_no_category_passes(self):
        """Uncategorised non-storable product -> categorised zone must pass."""
        move = self._make_move(self.product_no_cat, self.loc_zone_produce)
        self.assertTrue(move)

    def test_ac4_compatible_passes(self):
        """Fish product -> plain (non-zone) location must pass."""
        move = self._make_move(self.product_fish, self.loc_plain)
        self.assertTrue(move)

    def test_active_false_category_skipped(self):
        """Inactive zone category bypasses constraint (migration use-case)."""
        self.cat_produce.active = False
        try:
            move = self._make_move(self.product_fish, self.loc_zone_produce)
            self.assertTrue(move)
        finally:
            self.cat_produce.active = True

    def test_symmetric_incompatibility_both_ways(self):
        """Incompatibility declared only A->B blocks both A-into-B and B-into-A.

        Setup:  cat_produce.incompatible_category_ids = [cat_fish]  (one-sided)
        Assert: fish product into produce zone raises (A-product into B-zone)
                produce product into a fish-tagged zone also raises (B-product into A-zone)
        """
        # Create a zone tagged with cat_fish
        loc_zone_fish = self.env["stock.location"].create(
            {
                "name": "Zone Fish (sym test)",
                "location_id": self.loc_root.location_id.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": self.cat_fish.id,
            }
        )
        uom_unit = self.env.ref("uom.product_uom_unit")
        tmpl_produce = self.env["product.template"].create(
            {
                "name": "Produce Product",
                "type": "consu",
                "uom_id": uom_unit.id,
                "wms_zone_category_id": self.cat_produce.id,
            }
        )
        product_produce = tmpl_produce.product_variant_id

        # Direction 1: fish product into produce zone (original direction)
        with self.assertRaises(ValidationError):
            self._make_move(self.product_fish, self.loc_zone_produce)

        # Direction 2: produce product into fish zone (reverse direction — symmetric)
        with self.assertRaises(ValidationError):
            self._make_move(product_produce, loc_zone_fish)

    def test_putaway_resolved_incompatible_dest_raises(self):
        """Move-line with putaway-resolved incompatible child zone dest raises ValidationError.

        This test covers two complementary enforcement paths:
          1. Direct move-line constraint (@api.constrains on stock.move.line): fires
             when a move line's location_dest_id is set to an incompatible zone child,
             which is exactly what putaway rules produce after _action_assign resolves
             the header dest to the actual landing zone.
          2. The _action_assign override (verified separately via the move helper call
             path) iterates move_line_ids and calls _wms_check_zone_pair after super().

        Setup:
          - Parent zone: untagged / compatible (passes header constraint on stock.move)
          - Child zone: tagged cat_fish (incompatible with cat_produce)
          - Move line set directly to child zone to simulate putaway resolution
        """
        # Parent zone — untagged (no wms_zone_category_id)
        loc_parent = self.env["stock.location"].create(
            {
                "name": "Parent Zone (putaway test)",
                "location_id": self.loc_root.location_id.id,
                "usage": "internal",
                "is_zone": True,
            }
        )
        # Child zone — tagged cat_fish (incompatible with produce products)
        loc_child_fish = self.env["stock.location"].create(
            {
                "name": "Child Zone Fish (putaway test)",
                "location_id": loc_parent.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": self.cat_fish.id,
            }
        )
        uom_unit = self.env.ref("uom.product_uom_unit")
        tmpl_produce = self.env["product.template"].create(
            {
                "name": "Produce Product 2",
                "type": "consu",
                "uom_id": uom_unit.id,
                "wms_zone_category_id": self.cat_produce.id,
            }
        )
        product_produce = tmpl_produce.product_variant_id

        # Create move with header dest = parent (untagged) → header constraint passes
        move = self.env["stock.move"].create(
            {
                "product_id": product_produce.id,
                "product_uom_qty": 1.0,
                "uom_id": product_produce.uom_id.id,
                "location_id": self.loc_root.id,
                "location_dest_id": loc_parent.id,
            }
        )

        # Simulate putaway resolution: create a move line pointing to the incompatible
        # child zone (exactly what stock._action_assign produces after applying putaway).
        # The @api.constrains on stock.move.line must raise here.
        with self.assertRaises(ValidationError):
            self.env["stock.move.line"].create(
                {
                    "move_id": move.id,
                    "product_id": product_produce.id,
                    "uom_id": product_produce.uom_id.id,
                    "quantity": 1.0,
                    "location_id": self.loc_root.id,
                    "location_dest_id": loc_child_fish.id,  # putaway-resolved dest
                }
            )

    def test_putaway_compatible_child_no_error(self):
        """Compatible product into a compatible child zone via putaway -> no error.

        Negative/false-positive guard: a compatible putaway placement must complete
        without ValidationError (no false positives).
        """
        # Child zone tagged cat_produce — compatible with produce product
        loc_child_produce = self.env["stock.location"].create(
            {
                "name": "Child Zone Produce (compat test)",
                "location_id": self.loc_root.location_id.id,
                "usage": "internal",
                "is_zone": True,
                "wms_zone_category_id": self.cat_produce.id,
            }
        )
        uom_unit = self.env.ref("uom.product_uom_unit")
        tmpl_produce = self.env["product.template"].create(
            {
                "name": "Produce Product 3",
                "type": "consu",
                "uom_id": uom_unit.id,
                "wms_zone_category_id": self.cat_produce.id,
            }
        )
        product_produce = tmpl_produce.product_variant_id

        # Create move targeting the produce-compatible child zone
        move = self.env["stock.move"].create(
            {
                "product_id": product_produce.id,
                "product_uom_qty": 1.0,
                "uom_id": product_produce.uom_id.id,
                "location_id": self.loc_root.id,
                "location_dest_id": loc_child_produce.id,
            }
        )

        # Move line with same compatible dest must NOT raise
        line = self.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "product_id": product_produce.id,
                "uom_id": product_produce.uom_id.id,
                "quantity": 1.0,
                "location_id": self.loc_root.id,
                "location_dest_id": loc_child_produce.id,
            }
        )
        self.assertTrue(line)

    def _storable_without_category(self):
        """A storable product whose category was emptied after creation."""
        product = self.env["product.product"].create(
            {
                "name": "Storable Emptied Category",
                "is_storable": True,
                "wms_zone_category_id": self.cat_produce.id,
            }
        )
        product.product_tmpl_id.wms_zone_category_id = False
        return product

    def _move_done(self, product, dest):
        """Unpalletised stock moved into ``dest``, reserved then validated.

        The header check refuses at creation without ``wms_pallet``; with it,
        the pallet is unknown there and the line check refuses at reservation.
        """
        self.env["stock.quant"]._update_available_quantity(product, self.loc_root, 1.0)
        move = self._make_move(product, dest)
        move._action_confirm()
        move._action_assign()
        move.picked = True
        move._action_done()
        return move

    def test_storable_without_category_refused_in_categorised_zone(self):
        """Goods without category do not enter a categorised zone unchecked."""
        product = self._storable_without_category()
        with self.assertRaisesRegex(ValidationError, "has no storage category"):
            self._move_done(product, self.loc_zone_produce)

    def test_storable_archived_category_refused_in_categorised_zone(self):
        """An archived product category counts as none."""
        product = self.env["product.product"].create(
            {
                "name": "Storable Archived Category",
                "is_storable": True,
                "wms_zone_category_id": self.cat_fish.id,
            }
        )
        self.cat_fish.active = False
        with self.assertRaisesRegex(ValidationError, "has no storage category"):
            self._move_done(product, self.loc_zone_produce)

    def test_storable_without_category_passes_with_derogation(self):
        """A valid derogation lets the uncategorised goods through."""
        product = self._storable_without_category()
        self.env["wms.zone.derogation"].create(
            {
                "product_id": product.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Uncategorised goods admitted while classified.",
            }
        )
        move = self._move_done(product, self.loc_zone_produce)
        self.assertEqual(move.state, "done")

    def test_storable_compatible_category_unchanged(self):
        """A storable product with a compatible category still enters."""
        product = self.env["product.product"].create(
            {
                "name": "Storable Produce",
                "is_storable": True,
                "wms_zone_category_id": self.cat_produce.id,
            }
        )
        move = self._move_done(product, self.loc_zone_produce)
        self.assertEqual(move.state, "done")

    def test_storable_without_category_accepted_without_zone_category(self):
        """A destination without zone category still accepts it."""
        product = self._storable_without_category()
        for dest in (self.loc_zone_no_cat, self.loc_plain):
            move = self._move_done(product, dest)
            self.assertEqual(move.state, "done")

    def test_forced_quantity_reservation(self):
        """Odoo 20 reserves a forced quantity: ``_action_assign(force_qty=...)``.

        Overrides above this one (``stock_owner_restriction``, ``mrp``) always
        pass ``force_qty``: the zone override must accept and forward it.
        """
        product = self.env["product.product"].create(
            {"name": "Forced Product", "is_storable": True}
        )
        self.env["stock.quant"]._update_available_quantity(product, self.loc_root, 5.0)
        move = self._make_move(product, self.loc_plain)
        move._action_confirm()
        move._action_assign(force_qty=2.0)
        self.assertEqual(move.quantity, 2.0)
        self.assertEqual(move.move_line_ids.location_dest_id, self.loc_plain)
