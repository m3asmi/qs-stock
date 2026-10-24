# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une position inactive refuse le stock qui entre (décision du 12 octobre 2026).

Le plan d'adressage la dit « créée mais interdite à l'affectation » : le moteur
ne la propose déjà plus ; un mouvement saisi à la main y entrait pourtant. Le
refus est opposé à la validation, comme la réservation d'un client. Le stock
déjà là en sort librement, et un inventaire sur place reste possible.
"""
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestInactivePositionGuard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.cat_frozen = neutral_zone_categories(cls.env)[0]
        cls.product = cls.env["product.product"].create(
            {
                "name": "Inactive guard product",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_frozen.id,
            }
        )
        zone = cls.Location.create(
            {
                "name": "Zone INACT",
                "usage": "internal",
                "location_id": warehouse.lot_stock_id.id,
                "is_zone": True,
            }
        )
        cls.source = cls._position("INACT-P01", zone)
        cls.target = cls._position("INACT-P02", zone)
        cls.reason_label = dict(
            cls.Location._fields["wms_inactive_reason"]._description_selection(cls.env)
        )["maintenance"]

    @classmethod
    def _position(cls, name, parent):
        return cls.Location.create(
            {
                "name": name,
                "usage": "internal",
                "location_id": parent.id,
                "wms_zone_category_id": cls.cat_frozen.id,
            }
        )

    def _move(self, source, destination):
        """Mouvement interne réservé et prélevé de 5 unités."""
        self.env["stock.quant"]._update_available_quantity(self.product, source, 5.0)
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product.uom_id.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.state, "assigned")
        move.move_line_ids.location_dest_id = destination
        move.picked = True
        return move

    def _assert_refused(self, move, location):
        with self.assertRaises(ValidationError) as caught:
            move._action_done()
        message = str(caught.exception)
        self.assertIn(location.display_name, message, "la position est nommée")
        self.assertIn(self.reason_label, message, "le motif est nommé")
        self.assertIn(self.product.display_name, message, "l'article est nommé")
        self.assertNotEqual(move.state, "done")

    def test_move_into_an_inactive_position_is_refused(self):
        self.target.wms_inactive_reason = "maintenance"
        move = self._move(self.source, self.target)
        self._assert_refused(move, self.target)

    def test_position_made_inactive_after_reservation_refuses_validation(self):
        move = self._move(self.source, self.target)
        self.target.wms_inactive_reason = "maintenance"
        self._assert_refused(move, self.target)

    def test_stock_leaves_an_inactive_position(self):
        self.source.wms_inactive_reason = "maintenance"
        move = self._move(self.source, self.target)
        move._action_done()
        self.assertEqual(move.state, "done")
        self.assertEqual(
            self.product.with_context(location=self.source.id).qty_available, 0.0
        )

    def test_active_position_is_unaffected(self):
        move = self._move(self.source, self.target)
        move._action_done()
        self.assertEqual(move.state, "done")
        self.assertEqual(
            self.product.with_context(location=self.target.id).qty_available, 5.0
        )

    def test_inventory_adjustment_in_place_is_allowed(self):
        """Compter une position inactive corrige ce qui s'y trouve déjà."""
        self.env["stock.quant"]._update_available_quantity(self.product, self.target, 2.0)
        self.target.wms_inactive_reason = "maintenance"
        quant = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id), ("location_id", "=", self.target.id)]
        )
        quant.with_context(inventory_mode=True).inventory_quantity = 3.0
        quant.action_apply_inventory()
        self.assertEqual(quant.quantity, 3.0)

    def test_done_adjustment_redirected_into_an_inactive_position_is_refused(self):
        """Le comptage n'est exempté que sur place : redirigé, il entre."""
        quant = self.env["stock.quant"].with_context(inventory_mode=True).create(
            {
                "product_id": self.product.id,
                "location_id": self.source.id,
                "inventory_quantity": 4.0,
            }
        )
        quant.action_apply_inventory()
        line = self.env["stock.move.line"].search(
            [
                ("product_id", "=", self.product.id),
                ("location_dest_id", "=", self.source.id),
                ("is_inventory", "=", True),
                ("state", "=", "done"),
            ]
        )
        self.assertEqual(len(line), 1)
        self.target.wms_inactive_reason = "maintenance"
        with self.assertRaises(ValidationError) as caught:
            line.location_dest_id = self.target
        self.assertIn(self.target.display_name, str(caught.exception))

    def _done_outbound_from_inactive_source(self):
        """Ligne faite qui a sorti 5 unités d'une position devenue inactive."""
        move = self._move(self.source, self.target)
        move._action_done()
        self.source.wms_inactive_reason = "maintenance"
        return move.move_line_ids

    def test_done_outbound_line_lowered_from_an_inactive_source_is_refused(self):
        """Sortir moins rend des unités à la position inactive."""
        line = self._done_outbound_from_inactive_source()
        with self.assertRaises(ValidationError) as caught:
            line.quantity = 4.0
        self.assertIn(self.source.display_name, str(caught.exception))

    def test_done_outbound_line_source_moved_away_from_inactive_is_refused(self):
        """Changer la source rend toute la quantité à la position inactive."""
        line = self._done_outbound_from_inactive_source()
        other = self._position("INACT-P04", self.source.location_id)
        with self.assertRaises(ValidationError) as caught:
            line.location_id = other
        self.assertIn(self.source.display_name, str(caught.exception))

    def test_done_outbound_line_raised_from_an_inactive_source_is_allowed(self):
        """Sortir davantage d'une position inactive reste permis."""
        line = self._done_outbound_from_inactive_source()
        line.quantity = 6.0
        self.assertEqual(line.quantity, 6.0)

    def test_done_in_place_line_given_another_quant_is_refused(self):
        """``quant_id`` réécrit la source : la ligne sur place devient une entrée."""
        self.target.wms_inactive_reason = "maintenance"
        move = self._move(self.target, self.target)
        move._action_done()
        self.env["stock.quant"]._update_available_quantity(self.product, self.source, 3.0)
        quant = self.env["stock.quant"].search(
            [("product_id", "=", self.product.id), ("location_id", "=", self.source.id)]
        )
        with self.assertRaises(ValidationError):
            move.move_line_ids.write({"quant_id": quant.id})

    def test_intake_raised_on_one_line_is_not_offset_by_another(self):
        """Une unité de plus qui entre n'est pas compensée par une unité de
        plus qui sort, sur une autre ligne corrigée en même temps."""
        inbound = self._move(self.source, self.target)
        inbound._action_done()
        other = self._position("INACT-P05", self.source.location_id)
        outbound = self._move(self.target, other)
        outbound._action_done()
        self.target.wms_inactive_reason = "maintenance"
        with self.assertRaises(ValidationError):
            (inbound.move_line_ids | outbound.move_line_ids).write({"quantity": 6.0})

    def test_pending_adjustment_redirected_into_an_inactive_position_is_refused(self):
        """Un comptage de A dont la ligne est redirigée vers B n'est plus un
        comptage sur place : sa validation est refusée."""
        self.target.wms_inactive_reason = "maintenance"
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 2.0,
                "uom_id": self.product.uom_id.id,
                "location_id": self.product.property_stock_inventory.id,
                "location_dest_id": self.source.id,
                "is_inventory": True,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertTrue(move.move_line_ids)
        move.move_line_ids.location_dest_id = self.target
        move.picked = True
        self._assert_refused(move, self.target)

    def test_done_line_reset_to_progress_into_an_inactive_source_is_refused(self):
        """Remettre en cours une ligne faite rend le stock à sa source."""
        line = self._done_outbound_from_inactive_source()
        with self.assertRaises(ValidationError) as caught:
            line._action_reset_to_progress()
        self.assertIn(self.source.display_name, str(caught.exception))

    def test_done_line_identity_swapped_into_an_inactive_position_is_refused(self):
        """Même quantité, autre lot, colis ou propriétaire : c'est un autre
        stock qui entre dans la position inactive."""
        swaps = {
            "lot_id": lambda: self.env["stock.lot"].create(
                {"name": "INACT-LOT", "product_id": self.product.id}
            ),
            "result_package_id": lambda: self.env["stock.package"].create(
                {"name": "INACT-PACK"}
            ),
            "owner_id": lambda: self.env["res.partner"].create({"name": "INACT-OWNER"}),
        }
        for field, make in swaps.items():
            with self.subTest(field=field):
                self.target.wms_inactive_reason = False
                move = self._move(self.source, self.target)
                move._action_done()
                self.target.wms_inactive_reason = "maintenance"
                with self.assertRaises(ValidationError):
                    move.move_line_ids.write({field: make().id})

    def test_internal_move_flagged_inventory_is_refused(self):
        """Seul un vrai comptage, venu de l'emplacement d'inventaire, est
        exempté : le drapeau ``is_inventory`` posé sur un mouvement interne
        ne suffit pas."""
        self.target.wms_inactive_reason = "maintenance"
        move = self._move(self.source, self.target)
        move.is_inventory = True
        self._assert_refused(move, self.target)

    def test_done_line_uom_raised_in_an_inactive_position_is_refused(self):
        """Une unité plus grande, même quantité saisie : plus de stock entre."""
        move = self._move(self.source, self.target)
        move._action_done()
        self.target.wms_inactive_reason = "maintenance"
        with self.assertRaises(ValidationError):
            move.move_line_ids.uom_id = self.env.ref("uom.product_uom_dozen")

    def test_done_line_source_changed_into_its_inactive_destination_is_refused(self):
        """Une ligne restée sur place devient une entrée si sa source change."""
        self.target.wms_inactive_reason = "maintenance"
        move = self._move(self.target, self.target)
        move._action_done()
        self.assertEqual(move.state, "done", "rester sur place est permis")
        with self.assertRaises(ValidationError):
            move.move_line_ids.location_id = self.source

    def test_done_line_redirected_into_an_inactive_position_is_refused(self):
        """Corriger une ligne faite replace le stock sans ``_action_done``."""
        move = self._move(self.source, self.target)
        move._action_done()
        other = self._position("INACT-P03", self.target.location_id)
        other.wms_inactive_reason = "maintenance"
        with self.assertRaises(ValidationError) as caught:
            move.move_line_ids.location_dest_id = other
        self.assertIn(other.display_name, str(caught.exception))

    def test_done_line_raised_in_an_inactive_position_is_refused(self):
        move = self._move(self.source, self.target)
        move._action_done()
        self.target.wms_inactive_reason = "maintenance"
        with self.assertRaises(ValidationError):
            move.move_line_ids.quantity = 6.0
        # Corriger à la baisse retire du stock : permis.
        move.move_line_ids.quantity = 4.0
        self.assertEqual(move.move_line_ids.quantity, 4.0)

    def test_line_added_to_a_done_move_is_refused(self):
        move = self._move(self.source, self.target)
        move._action_done()
        self.target.wms_inactive_reason = "maintenance"
        with self.assertRaises(ValidationError):
            self.env["stock.move.line"].create(
                {
                    "move_id": move.id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "quantity": 1.0,
                    "location_id": self.source.id,
                    "location_dest_id": self.target.id,
                }
            )
