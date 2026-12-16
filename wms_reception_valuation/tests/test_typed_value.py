# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La valeur saisie pour le camion et le reliquat (« Le reste exact », 8 octobre 2026).

La valeur écrite pour le camion est gardée à part de la somme des palettes ; le
reliquat sans palette d'une réception comptée court en prend le reste.
"""

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_reception_valuation.typed_value_migration import (
    migrate_typed_values,
)

from .test_wms_reception_valuation import _wms_category_vals


class TypedValueCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.in_type = cls.env.ref("stock.warehouse0").in_type_id
        cls.supplier = cls.env.ref("stock.stock_location_suppliers")
        cls.stock_location = cls.env.ref("stock.stock_location_stock")
        cls.owner = cls.env["res.partner"].create({"name": "Typed Value Client"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Typed Value Product",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")

    def _reception(self, value, quantity=22.0):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
                "wms_valeur_declaree": value,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": quantity,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.supplier.id,
                            "location_dest_id": self.stock_location.id,
                        }
                    )
                ],
            }
        )

    def _pallet(self, picking, value):
        return self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.product.id,
                "dimension_id": self.dimension.id,
                "declared_value": value,
                "picking_id": picking.id,
            }
        )

    def _split(self, picking, kept):
        """« Séparer » avant validation : la réception garde ``kept`` cartons."""
        picking.action_confirm()
        picking.move_ids.quantity = kept
        picking.action_split_transfer()
        return picking.backorder_ids

    def _assert_shared(self, picking, detached):
        """22 cartons tapés pour 300, 16 gardés : 6 / 22 de la valeur partent."""
        self.assertEqual(detached.wms_valeur_declaree, 81.82, "300 × 6 / 22")
        self.assertEqual(picking.wms_valeur_declaree, 218.18, "300 - 81.82")
        self.assertEqual(detached.wms_valeur_saisie, 81.82)
        self.assertEqual(picking.wms_valeur_saisie, 218.18)


# at_install, comme les autres tests du module : une réception s'y valide sans
# fiche de contrôle ni circuit d'approbation, qui viennent de modules chargés après.
@tagged("at_install", "-post_install")
class TestTypedValue(TypedValueCase):
    def test_typed_value_is_kept_apart_from_the_pallet_total(self):
        picking = self._reception(300.0)
        self.assertEqual(picking.wms_valeur_saisie, 300.0)
        self._pallet(picking, 100.0)
        self.assertEqual(picking.wms_valeur_declaree, 100.0, "ses palettes")
        self.assertEqual(picking.wms_valeur_saisie, 300.0, "jamais remplacée")
        picking.wms_valeur_declaree = 250.0
        self.assertEqual(picking.wms_valeur_saisie, 250.0, "une valeur écrite")

    def test_backorder_without_pallet_takes_the_rest_of_the_typed_value(self):
        picking = self._reception(300.0)
        self._pallet(picking, 100.0)
        self._pallet(picking, 100.0)
        picking.action_confirm()
        picking.move_ids._set_quantity_done(16.0)
        picking.move_line_ids.owner_id = self.owner
        Form.from_action(self.env, picking.button_validate()).save().process()
        backorder = picking.backorder_ids
        self.assertEqual(picking.wms_valeur_declaree, 200.0)
        self.assertEqual(backorder.wms_valeur_declaree, 100.0, "300 - 200")
        self.assertEqual(backorder.wms_valeur_saisie, 100.0)
        self._pallet(backorder, 80.0)
        self.assertEqual(backorder.wms_valeur_declaree, 80.0, "ses palettes priment")

    def test_missing_share_counts_in_the_reception_units(self):
        # Palettes reçues à la valeur saisie : le reliquat prend le prorata,
        # compté en cartons de la réception, pas en unités des articles.
        unit = self.env.ref("uom.product_uom_unit")
        carton_12, carton_6 = self.env["uom.uom"].create(
            [
                {
                    "name": "Carton of %s" % size,
                    "relative_factor": size,
                    "relative_uom_id": unit.id,
                }
                for size in (12.0, 6.0)
            ]
        )
        other = self.env["product.product"].create(
            {
                "name": "Typed Value Product 6",
                "is_storable": True,
                **_wms_category_vals(self.env),
            }
        )
        lines = ((self.product, carton_12, 1.0), (other, carton_6, 2.0))
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.in_type.id,
                "location_id": self.supplier.id,
                "location_dest_id": self.stock_location.id,
                "wms_valeur_declaree": 300.0,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_uom_qty": cartons,
                            "uom_id": carton.id,
                            "location_id": self.supplier.id,
                            "location_dest_id": self.stock_location.id,
                        }
                    )
                    for product, carton, cartons in lines
                ],
            }
        )
        self._pallet(picking, 300.0)
        picking.action_confirm()
        # Un carton de chaque article reçu ; le second carton de 6 manque.
        for move in picking.move_ids:
            move._set_quantity_done(1.0)
        picking.move_line_ids.owner_id = self.owner
        Form.from_action(self.env, picking.button_validate()).save().process()
        # Un carton sur trois : 100 ; compté en unités des articles, 6 sur 24 : 75.
        self.assertEqual(picking.backorder_ids.wms_valeur_declaree, 100.0)

    def test_missing_share_is_never_below_a_cent(self):
        picking = self._reception(1.0, quantity=1000.0)
        self._pallet(picking, 1.0)
        picking.action_confirm()
        picking.move_ids._set_quantity_done(999.0)
        picking.move_line_ids.owner_id = self.owner
        Form.from_action(self.env, picking.button_validate()).save().process()
        self.assertEqual(picking.backorder_ids.wms_valeur_declaree, 0.01)

    def test_nothing_received_takes_no_estimate(self):
        # Rien de reçu : l'estimation du reliquat d'une réception validée court
        # ne s'applique pas. « Séparer » partage la valeur saisie à part
        # (test_split_shares_the_typed_value_pro_rata).
        picking = self._reception(300.0)
        picking.action_confirm()
        detached = picking._create_backorder_picking()
        self.assertEqual(picking.wms_valeur_declaree, 300.0)
        self.assertFalse(detached.wms_valeur_declaree, "aucune estimation")

    def test_upgrade_gives_open_receptions_their_current_value(self):
        draft = self._reception(110.0)
        ready = self._reception(120.0)
        ready.action_confirm()
        done = self._reception(130.0)
        done.action_confirm()
        done.move_ids._set_quantity_done(22.0)
        done.move_line_ids.owner_id = self.owner
        done.button_validate()
        cancelled = self._reception(140.0)
        cancelled.action_cancel()
        kept = self._reception(150.0)
        self._pallet(kept, 90.0)
        receptions = draft | ready | done | cancelled
        # Avant la mise à jour, la colonne est vide.
        receptions.write({"wms_valeur_saisie": False})
        migrate_typed_values(self.env)
        self.assertEqual(
            receptions.mapped("wms_valeur_saisie"), [110.0, 120.0, 0.0, 0.0]
        )
        self.assertEqual(kept.wms_valeur_saisie, 150.0, "jamais remplacée")

    def test_split_shares_the_typed_value_pro_rata(self):
        picking = self._reception(300.0)
        self._assert_shared(picking, self._split(picking, kept=16.0))

    def test_split_part_with_pallets_is_worth_them(self):
        picking = self._reception(300.0)
        self._pallet(picking, 120.0)
        detached = self._split(picking, kept=16.0)
        self.assertEqual(picking.wms_valeur_declaree, 120.0, "ses palettes")
        self.assertEqual(detached.wms_valeur_declaree, 81.82, "sa part, sans palette")

    def test_split_ignores_cancelled_lines(self):
        # « Séparer » emporte aussi une ligne annulée, de quantité nulle : sa
        # demande ne compte ni dans la part détachée ni dans le total.
        other = self.env["product.product"].create(
            {
                "name": "Typed Value Cancelled",
                "is_storable": True,
                **_wms_category_vals(self.env),
            }
        )
        picking = self._reception(300.0)
        picking.write(
            {
                "move_ids": [
                    Command.create(
                        {
                            "product_id": other.id,
                            "product_uom_qty": 22.0,
                            "uom_id": other.uom_id.id,
                            "location_id": self.supplier.id,
                            "location_dest_id": self.stock_location.id,
                        }
                    )
                ]
            }
        )
        picking.action_confirm()
        cancelled = picking.move_ids.filtered(lambda move: move.product_id == other)
        cancelled._action_cancel()
        (picking.move_ids - cancelled).quantity = 16.0
        picking.action_split_transfer()
        self._assert_shared(picking, picking.backorder_ids)

    def test_split_below_two_cents_stays_refused(self):
        picking = self._reception(0.01)
        with self.assertRaises(ValidationError):
            self._split(picking, kept=16.0)


# post_install : la scission se rejoue avec tous les modules installés par la
# porte, dont wms_audit_config, qui relit la réception détachée pendant sa
# création, une fois sortie du brouillon.
@tagged("post_install", "-at_install")
class TestSplitAllModules(TypedValueCase):
    def test_split_shares_the_typed_value_with_all_modules(self):
        picking = self._reception(300.0)
        self._assert_shared(picking, self._split(picking, kept=16.0))
