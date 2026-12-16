# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Réservation et capacité au déplacement (décision du 11 octobre 2026).

Le moteur de proposition ne proposait déjà pas la zone d'un autre client ; un
déplacement saisi à la main y entrait pourtant. La réservation est désormais
opposée à la validation de tout mouvement. La capacité, elle, avertit sans
bloquer.
"""
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories


@tagged("-at_install", "post_install")
class TestMoveReservationGuard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Location = cls.env["stock.location"]
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.stock_loc = warehouse.lot_stock_id
        cls.cat_frozen = neutral_zone_categories(cls.env)[0]
        cls.dim_euro = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.alpha = cls.env["res.partner"].create({"name": "Client Alpha"})
        cls.beta = cls.env["res.partner"].create({"name": "Client Beta"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Crevettes congelées",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_frozen.id,
                "weight": 10.0,
            }
        )
        cls.zone_shared = cls._make_location("Zone MUT", cls.stock_loc, is_zone=True)
        cls.bin_source = cls._make_location("MUT-P01", cls.zone_shared)
        cls.bin_shared = cls._make_location("MUT-P02", cls.zone_shared)
        cls.zone_reserved = cls._make_location(
            "Zone RES", cls.stock_loc, is_zone=True
        )
        cls.bin_reserved = cls._make_location("RES-P01", cls.zone_reserved)

    @classmethod
    def _make_location(cls, name, parent, is_zone=False, **values):
        vals = {"name": name, "usage": "internal", "location_id": parent.id}
        if is_zone:
            vals["is_zone"] = True
        else:
            vals["wms_zone_category_id"] = cls.cat_frozen.id
        vals.update(values)
        location = cls.Location.create(vals)
        cls.env.flush_all()
        return location

    def _pallet_package(self, owner):
        """Colis porté par une palette de ``owner``."""
        package = self.env["stock.package"].create({"name": "PAL-%s" % owner.name})
        self.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": self.product.id,
                "sanitary_category_id": self.cat_frozen.id,
                "dimension_id": self.dim_euro.id,
                "carton_qty": 5,
                "package_id": package.id,
            }
        )
        return package

    def _move(self, destination, owner=None, package=None):
        """Mouvement interne réservé de 5 unités, du stock de ``owner``."""
        self.env["stock.quant"]._update_available_quantity(
            self.product,
            self.bin_source,
            5.0,
            package_id=package,
            owner_id=owner,
        )
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product.uom_id.id,
                "location_id": self.bin_source.id,
                "location_dest_id": destination.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.state, "assigned")
        move.move_line_ids.location_dest_id = destination
        move.picked = True
        return move

    def _assert_refused(self, move, location, client):
        with self.assertRaises(ValidationError) as caught:
            move._action_done()
        message = str(caught.exception)
        self.assertIn(location.display_name, message)
        self.assertIn(client.display_name, message)
        self.assertNotEqual(move.state, "done")
        return message

    # ── Réservation ─────────────────────────────────────────────────────

    def test_other_client_pallet_is_refused(self):
        self.zone_reserved.wms_reserved_owner_id = self.beta
        package = self._pallet_package(self.alpha)
        pallet = self.env["wms.pallet"].search([("package_id", "=", package.id)])
        move = self._move(self.bin_reserved, owner=self.alpha, package=package)
        self.assertEqual(move.move_line_ids.owner_id, self.alpha)
        message = self._assert_refused(move, self.bin_reserved, self.beta)
        self.assertIn(pallet.display_name, message, "la palette est nommée")

    def test_own_client_pallet_enters(self):
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(
            self.bin_reserved, owner=self.beta, package=self._pallet_package(self.beta)
        )
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_unreserved_location_stays_open(self):
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(self.bin_shared, owner=self.alpha)
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_reservation_on_an_intermediate_parent_is_refused(self):
        aisle = self._make_location("Allée RES-A", self.zone_reserved, is_zone=False)
        deep_bin = self._make_location("RES-A-P01", aisle)
        aisle.wms_reserved_owner_id = self.beta
        move = self._move(deep_bin, owner=self.alpha)
        self._assert_refused(move, deep_bin, self.beta)

    def test_line_without_owner_is_refused(self):
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(self.bin_reserved)
        self.assertFalse(move.move_line_ids.owner_id)
        message = self._assert_refused(move, self.bin_reserved, self.beta)
        self.assertIn(self.product.display_name, message, "l'article est nommé")

    def test_pallet_owner_stands_for_a_line_without_owner(self):
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(self.bin_reserved, package=self._pallet_package(self.beta))
        self.assertFalse(move.move_line_ids.owner_id)
        move._action_done()
        self.assertEqual(move.state, "done")

    def test_done_line_redirected_into_a_reserved_location_is_refused(self):
        """Corriger une ligne faite replace le stock sans ``_action_done``."""
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(self.bin_shared, owner=self.alpha)
        move._action_done()
        line = move.move_line_ids
        self.assertEqual(line.state, "done")

        with self.assertRaises(ValidationError) as caught:
            line.location_dest_id = self.bin_reserved
        self.assertIn(self.bin_reserved.display_name, str(caught.exception))
        self.assertIn(self.beta.display_name, str(caught.exception))

    def test_done_line_losing_its_owner_in_a_reserved_location_is_refused(self):
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(self.bin_reserved, owner=self.beta)
        move._action_done()

        with self.assertRaises(ValidationError):
            move.move_line_ids.owner_id = self.alpha

    def test_line_added_to_a_done_move_is_refused(self):
        """Une ligne créée sur un mouvement fait met le stock à jour sans
        ``_action_done``."""
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(self.bin_shared, owner=self.alpha)
        move._action_done()

        with self.assertRaises(ValidationError):
            self.env["stock.move.line"].create(
                {
                    "move_id": move.id,
                    "product_id": self.product.id,
                    "uom_id": self.product.uom_id.id,
                    "quantity": 1.0,
                    "location_id": self.bin_source.id,
                    "location_dest_id": self.bin_reserved.id,
                    "owner_id": self.alpha.id,
                }
            )

    def test_done_line_quantity_raised_in_a_reserved_location_is_refused(self):
        move = self._move(self.bin_reserved, owner=self.alpha)
        move._action_done()
        self.zone_reserved.wms_reserved_owner_id = self.beta

        with self.assertRaises(ValidationError):
            move.move_line_ids.quantity = 6.0

    def test_source_pallet_owner_prevails_over_destination_pallet(self):
        """Le propriétaire est celui de la palette déplacée, pas celle d'arrivée."""
        self.zone_reserved.wms_reserved_owner_id = self.beta
        move = self._move(self.bin_reserved, package=self._pallet_package(self.alpha))
        move.move_line_ids.result_package_id = self._pallet_package(self.beta)

        # La validation est refusée dès la garde de contenu de wms_pallet
        # (marchandise d'Alpha dans une palette de Beta) ; la règle de
        # réservation, seule sous test ici, s'appelle donc directement.
        with self.assertRaises(ValidationError) as caught:
            move.move_line_ids._wms_check_owner_reservation()
        self.assertIn(self.bin_reserved.display_name, str(caught.exception))
        self.assertIn(self.beta.display_name, str(caught.exception))
        with self.assertRaises(UserError):
            move._action_done()
        self.assertNotEqual(move.state, "done")

    # ── Capacité ────────────────────────────────────────────────────────

    def test_pallet_format_warns_only_where_capacities_are_declared(self):
        """Comme le filtre du moteur : sans capacité déclarée, tout format passe."""
        euro = self.env["stock.package.type"].create({"name": "Euro guard"})
        other = self.env["stock.package.type"].create({"name": "US guard"})
        self.dim_euro.wms_package_type_id = euro
        open_storage = self.env["stock.storage.category"].create(
            {"name": "Sans capacité", "max_weight": 100000.0}
        )
        us_storage = self.env["stock.storage.category"].create(
            {
                "name": "US seulement",
                "max_weight": 100000.0,
                "capacity_ids": [(0, 0, {"package_type_id": other.id, "quantity": 5})],
            }
        )
        bin_open = self._make_location(
            "MUT-P04", self.zone_shared, storage_category_id=open_storage.id
        )
        bin_us = self._make_location(
            "MUT-P05", self.zone_shared, storage_category_id=us_storage.id
        )
        move = self._move(self.bin_shared, package=self._pallet_package(self.alpha))
        line = move.move_line_ids

        line.location_dest_id = bin_open
        self.assertFalse(line._onchange_wms_capacity_warning())
        line.location_dest_id = bin_us
        self.assertIn("warning", line._onchange_wms_capacity_warning() or {})

    def test_over_capacity_warns_without_blocking(self):
        storage = self.env["stock.storage.category"].create(
            {"name": "Rack 1 kg", "max_weight": 1.0}
        )
        bin_full = self._make_location(
            "MUT-P03", self.zone_shared, storage_category_id=storage.id
        )
        move = self._move(self.bin_shared, owner=self.alpha)
        line = move.move_line_ids
        self.assertFalse(
            line._onchange_wms_capacity_warning(), "un emplacement libre n'avertit pas"
        )

        line.location_dest_id = bin_full
        result = line._onchange_wms_capacity_warning()

        self.assertIn("warning", result or {})
        self.assertIn(bin_full.display_name, result["warning"]["message"])
        self.assertIn(
            "weight, quantity or package capacity exceeded",
            result["warning"]["message"],
        )
        move._action_done()
        self.assertEqual(move.state, "done")
        self.assertEqual(line.location_dest_id, bin_full)

    def test_same_product_rule_names_the_rule_not_capacity(self):
        """Un autre produit présent : la règle de la catégorie est nommée."""
        storage = self.env["stock.storage.category"].create(
            {
                "name": "Mono-produit",
                "max_weight": 100000.0,
                "allow_new_product": "same",
            }
        )
        bin_mono = self._make_location(
            "MUT-P06", self.zone_shared, storage_category_id=storage.id
        )
        other = self.env["product.product"].create(
            {
                "name": "Calamars congelés",
                "is_storable": True,
                "wms_zone_category_id": self.cat_frozen.id,
            }
        )
        self.env["stock.quant"]._update_available_quantity(other, bin_mono, 1.0)
        move = self._move(self.bin_shared, owner=self.alpha)
        line = move.move_line_ids

        line.location_dest_id = bin_mono
        result = line._onchange_wms_capacity_warning()

        message = (result or {}).get("warning", {}).get("message", "")
        self.assertIn("only the same product", message)
        self.assertNotIn("capacity exceeded", message)
