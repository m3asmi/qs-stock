# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le transfert correctif d'une dérogation de palette emporte la palette entière.

Constaté deux fois à la recette client : le transfert correctif n'était qu'un
mouvement isolé, sans opération, sans colis ni propriétaire, que personne ne
pouvait exécuter, et la dérogation passait régularisée sur-le-champ. Il est
désormais une opération interne de l'entrepôt qui prend le colis de la palette
entier, avec son propriétaire ; la dérogation ne se régularise qu'à sa
validation.

wms_pallet dépend de ce module : il n'est installé qu'après lui, donc ces tests
tournent en post_install et s'écartent proprement sans wms_pallet.
"""
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests.common import new_test_user, tagged

from .test_zone_derogation import TestZoneDerogationBase


@tagged("post_install", "-at_install")
class TestZoneDerogationPalletTransfer(TestZoneDerogationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "wms.pallet" not in cls.env:
            return
        cls.fish_storable = cls.env["product.template"].create(
            {
                "name": "Fish pallet (derogation transfer)",
                "type": "consu",
                "is_storable": True,
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                "wms_zone_category_id": cls.cat_fish.id,
            }
        ).product_variant_id
        dimension = cls.env["wms.pallet.dimension"].search([], limit=1)
        if not dimension:
            dimension = cls.env["wms.pallet.dimension"].create(
                {
                    "name": "Test dim (derogation transfer)",
                    "length_mm": 1200,
                    "width_mm": 800,
                    "height_mm": 1500,
                }
            )
        cls.owner = cls.env["res.partner"].create({"name": "Client transfert correctif"})
        cls.package = cls.env["stock.package"].create({"name": "PAL-DEROG-TRANSFER"})
        # La palette est dans la zone interdite (entrée sous dérogation) : le
        # stock y est posé directement, sans rejouer l'entrée.
        cls.env["stock.quant"]._update_available_quantity(
            cls.fish_storable,
            cls.loc_zone_produce,
            10.0,
            package_id=cls.package,
            owner_id=cls.owner,
        )
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.fish_storable.id,
                "carton_qty": 10,
                "dimension_id": dimension.id,
                "package_id": cls.package.id,
            }
        )

    def setUp(self):
        super().setUp()
        if "wms.pallet" not in self.env:
            self.skipTest("wms_pallet not installed in this database")
        self.derog = self.env(user=self.user_authorize)["wms.zone.derogation"].create(
            {
                "pallet_ref": f"wms.pallet,{self.pallet.id}",
                "location_id": self.loc_zone_produce.id,
                "justification": "Palette entrée en zone interdite, à ressortir.",
                "corrective_dest_location_id": self.loc_compatible.id,
            }
        )

    def test_whole_pallet_is_transferred_then_the_derogation_is_regularized(self):
        self.assertEqual(self.pallet.location_id, self.loc_zone_produce)
        self.derog.action_plan_corrective_transfer()
        picking = self.derog.corrective_picking_id
        self.assertTrue(picking)
        self.assertEqual(self.derog.state, "active")
        self.assertTrue(self.derog.is_flagged)
        self.assertRecordValues(
            picking,
            [
                {
                    "picking_type_id": self.loc_zone_produce.warehouse_id.int_type_id.id,
                    "location_id": self.loc_zone_produce.id,
                    "location_dest_id": self.loc_compatible.id,
                    "owner_id": self.owner.id,
                }
            ],
        )
        self.assertEqual(self.derog.corrective_move_id, picking.move_ids)
        self.assertRecordValues(
            picking.move_line_ids,
            [
                {
                    "product_id": self.fish_storable.id,
                    "quantity": 10.0,
                    "package_id": self.package.id,
                    "result_package_id": self.package.id,
                    "owner_id": self.owner.id,
                }
            ],
        )

        picking.button_validate()

        self.assertEqual(picking.state, "done")
        self.assertEqual(self.package.location_id, self.loc_compatible)
        self.assertEqual(self.pallet.location_id, self.loc_compatible)
        self.assertEqual(self.package.quant_ids.owner_id, self.owner)
        self.assertEqual(self.derog.state, "regularized")
        self.derog.invalidate_recordset(["is_flagged"])
        self.assertFalse(self.derog.is_flagged)

    def test_moves_validated_without_the_transfer_regularize(self):
        """A corrective transfer completed move by move, without the
        transfer's own validation, regularizes the derogation too."""
        self.derog.action_plan_corrective_transfer()
        picking = self.derog.corrective_picking_id

        picking.move_ids.picked = True
        picking.move_ids._action_done()

        self.assertEqual(picking.state, "done")
        self.assertEqual(self.package.location_id, self.loc_compatible)
        self.assertEqual(self.derog.state, "regularized")

    def test_pallet_moves_carry_the_pallet_quantity_outside_tests(self):
        """Odoo opens the move of a whole-package line with a demand of 0, and
        ``action_confirm`` answers a zero demand with a wizard outside tests:
        the plan is run as outside tests to prove the demand is set first."""
        with patch("odoo.modules.module.current_test", None):
            self.derog.action_plan_corrective_transfer()
        moves = self.derog.corrective_picking_id.move_ids
        self.assertRecordValues(
            moves,
            [{"product_uom_qty": 10.0, "quantity": 10.0, "state": "assigned"}],
        )

    def test_pallet_reserved_by_another_transfer_is_refused(self):
        other = self.env["stock.move"].create(
            {
                "product_id": self.fish_storable.id,
                "product_uom_qty": 4.0,
                "uom_id": self.fish_storable.uom_id.id,
                "location_id": self.loc_zone_produce.id,
                "location_dest_id": self.loc_compatible.id,
            }
        )
        other._action_confirm()
        other._action_assign()
        self.assertEqual(other.move_line_ids.package_id, self.package)
        with self.assertRaisesRegex(ValidationError, "reserved by another transfer"):
            self.derog.action_plan_corrective_transfer()
        self.assertFalse(self.derog.corrective_move_id)
        self.assertFalse(
            self.env["stock.picking"].search([("origin", "=", self.derog.display_name)])
        )

    def test_open_transfer_refuses_a_second_one_and_a_cancelled_one_is_replanned(self):
        self.derog.action_plan_corrective_transfer()
        first = self.derog.corrective_picking_id
        with self.assertRaises(ValidationError):
            self.derog.action_plan_corrective_transfer()
        self.assertEqual(self.derog.corrective_picking_id, first)

        first.action_cancel()
        self.assertEqual(self.derog.state, "active")
        self.derog.action_plan_corrective_transfer()
        second = self.derog.corrective_picking_id
        self.assertNotEqual(second, first)
        self.assertEqual(second.move_line_ids.package_id, self.package)
        self.assertEqual(self.derog.state, "active")

    def test_product_derogation_leaves_a_client_pallet_in_place(self):
        """A product derogation carries out the product's goods off a pallet:
        a client's pallet of the same product, in the same location, is
        neither reserved nor moved, and does not hold back the regularization;
        its own derogation covers it."""
        self.env["stock.quant"]._update_available_quantity(
            self.fish_storable, self.loc_zone_produce, 6.0
        )
        derog = self.env(user=self.user_authorize)["wms.zone.derogation"].create(
            {
                "product_id": self.fish_storable.id,
                "location_id": self.loc_zone_produce.id,
                "justification": "Vrac du même article que la palette.",
                "corrective_dest_location_id": self.loc_compatible.id,
            }
        )
        derog.action_plan_corrective_transfer()
        picking = derog.corrective_picking_id
        self.assertRecordValues(
            picking.move_line_ids,
            [{"quantity": 6.0, "package_id": False, "owner_id": False}],
        )
        picking.button_validate()

        self.assertEqual(derog.state, "regularized")
        self.assertEqual(self.package.location_id, self.loc_zone_produce)
        self.assertRecordValues(
            self.package.quant_ids,
            [{"quantity": 10.0, "reserved_quantity": 0.0, "owner_id": self.owner.id}],
        )

    def test_deleting_the_first_move_keeps_the_open_transfer(self):
        """Odoo lets a cancelled move be deleted: the derogation keeps its
        transfer all the same, so a second one cannot be planned while the
        first holds an open move."""
        second_product = self.fish_storable.product_tmpl_id.copy(
            {"name": "Second fish on the pallet"}
        ).product_variant_id
        self.env["stock.quant"]._update_available_quantity(
            second_product,
            self.loc_zone_produce,
            4.0,
            package_id=self.package,
            owner_id=self.owner,
        )
        self.derog.action_plan_corrective_transfer()
        picking = self.derog.corrective_picking_id
        self.assertEqual(len(picking.move_ids), 2)
        manager = new_test_user(
            self.env, login="wms_derog_stock_manager", groups="stock.group_stock_manager"
        )
        first = self.derog.corrective_move_id.with_user(manager)
        first._action_cancel()
        first.unlink()
        self.assertEqual(picking.move_ids.state, "assigned")

        self.assertEqual(self.derog.corrective_picking_id, picking)
        with self.assertRaises(ValidationError):
            self.derog.action_plan_corrective_transfer()
        self.assertEqual(
            self.env["stock.picking"].search_count(
                [("origin", "=", self.derog.display_name)]
            ),
            1,
        )
        self.assertTrue(self.derog.corrective_transfer_open)
        self.assertEqual(self.derog.state, "active")

    def test_flag_follows_the_transfer_when_its_first_move_is_cancelled(self):
        """The flag of a regularized derogation follows its transfer: the
        first move cancelled and replaced, the goods carried out by the other,
        the derogation is regularized and no longer flagged."""
        self.derog.action_plan_corrective_transfer()
        picking = self.derog.corrective_picking_id
        first = self.derog.corrective_move_id
        replacement = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.fish_storable.id,
                "product_uom_qty": 10.0,
                "uom_id": self.fish_storable.uom_id.id,
                "location_id": self.loc_zone_produce.id,
                "location_dest_id": self.loc_compatible.id,
            }
        )
        first._action_cancel()
        replacement._action_confirm()
        replacement._action_assign()
        self.assertEqual(replacement.quantity, 10.0)

        picking.button_validate()

        self.assertEqual(picking.state, "done")
        self.assertEqual(self.derog.corrective_move_id.state, "cancel")
        self.assertEqual(self.derog.state, "regularized")
        self.derog.invalidate_recordset(["is_flagged"])
        self.assertFalse(self.derog.is_flagged)

    def _nested_pallet(self, parent_qty, child_owner):
        """A pallet whose package holds ``parent_qty`` of its own and a
        contained package of ``child_owner``."""
        parent = self.env["stock.package"].create({"name": "PAL-DEROG-NESTED"})
        child = self.env["stock.package"].create(
            {"name": "PAL-DEROG-NESTED-CHILD", "parent_package_id": parent.id}
        )
        Quant = self.env["stock.quant"]
        if parent_qty:
            Quant._update_available_quantity(
                self.fish_storable,
                self.loc_zone_produce,
                parent_qty,
                package_id=parent,
                owner_id=self.owner,
            )
        Quant._update_available_quantity(
            self.fish_storable,
            self.loc_zone_produce,
            3.0,
            package_id=child,
            owner_id=child_owner,
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.fish_storable.id,
                "carton_qty": int(parent_qty + 3),
                "dimension_id": self.pallet.dimension_id.id,
                "package_id": parent.id,
            }
        )
        derog = self.env(user=self.user_authorize)["wms.zone.derogation"].create(
            {
                "pallet_ref": f"wms.pallet,{pallet.id}",
                "location_id": self.loc_zone_produce.id,
                "justification": "Palette à colis contenus, à ressortir.",
                "corrective_dest_location_id": self.loc_compatible.id,
            }
        )
        return derog, parent, child

    def test_contained_package_of_another_owner_keeps_its_owner(self):
        other = self.env["res.partner"].create({"name": "Autre client"})
        derog, parent, child = self._nested_pallet(5.0, other)
        derog.action_plan_corrective_transfer()
        picking = derog.corrective_picking_id
        self.assertFalse(picking.owner_id)
        self.assertEqual(picking.move_line_ids.owner_id, self.owner | other)

        picking.button_validate()

        self.assertEqual(picking.state, "done")
        self.assertRecordValues(
            parent.quant_ids,
            [{"location_id": self.loc_compatible.id, "owner_id": self.owner.id}],
        )
        self.assertRecordValues(
            child.quant_ids,
            [{"location_id": self.loc_compatible.id, "owner_id": other.id}],
        )
        self.assertEqual(derog.state, "regularized")

    def test_goods_only_in_a_contained_package_are_transferred(self):
        derog, parent, child = self._nested_pallet(0.0, self.owner)
        derog.action_plan_corrective_transfer()
        picking = derog.corrective_picking_id
        self.assertEqual(picking.location_id, self.loc_zone_produce)
        self.assertEqual(picking.owner_id, self.owner)
        self.assertEqual(picking.move_line_ids.package_id, child)
