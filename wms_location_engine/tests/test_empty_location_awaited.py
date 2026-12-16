# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une position « vide seulement » attendant une palette n'est plus libre.

Une catégorie de stockage ``allow_new_product = 'empty'`` n'admet un nouveau
produit que dans un emplacement vide. ``_check_can_be_used`` ne regarde que le
stock en place : une palette en route vers la position la laissait proposer à
une autre, et deux palettes finissaient sur une position unitaire. Une ligne de
mouvement ouverte vers l'emplacement l'occupe désormais, comme une tâche de
rangement ouverte dans les autres WMS — sauf celle de la palette qu'on range.
"""
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.wms_zone_constraint.tests.common import neutral_zone_categories

AWAITED_REASON = "the storage category accepts only an empty location"


@tagged("-at_install", "post_install")
class TestEmptyLocationAwaited(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Engine = cls.env["wms.location.engine"]
        cls.Location = cls.env["stock.location"]
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.zone = cls.Location.create(
            {
                "name": "Zone vide seulement (tests)",
                "usage": "internal",
                "location_id": warehouse.lot_stock_id.id,
                "is_zone": True,
            }
        )
        cls.cat_frozen = neutral_zone_categories(cls.env)[0]
        cls.owner = cls.env["res.partner"].create({"name": "Client Vide"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article vide seulement",
                "is_storable": True,
                "wms_zone_category_id": cls.cat_frozen.id,
            }
        )
        cls.pkg_euro = cls.env["stock.package.type"].create({"name": "Euro (vide)"})
        cls.pkg_us = cls.env["stock.package.type"].create({"name": "US (vide)"})
        cls.dim_euro = cls.env["wms.pallet.dimension"].create(
            {"name": "Euro (vide, test)", "length_mm": 1200, "width_mm": 800,
             "height_mm": 1800, "wms_package_type_id": cls.pkg_euro.id}
        )
        cls.dim_us = cls.env["wms.pallet.dimension"].create(
            {"name": "US (vide, test)", "length_mm": 1219, "width_mm": 1016,
             "height_mm": 1800, "wms_package_type_id": cls.pkg_us.id}
        )
        cls.source = cls.Location.create(
            {"name": "Quai (tests)", "usage": "internal",
             "location_id": warehouse.lot_stock_id.id}
        )
        cls.us_pallet = cls._pallet(cls.dim_us)

    @classmethod
    def _pallet(cls, dimension, package=None):
        return cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.cat_frozen.id,
                "dimension_id": dimension.id,
                "carton_qty": 1,
                "package_id": package.id if package else False,
            }
        )

    def _position(self, rule="empty"):
        """Position qui admet une palette Euro et une palette US."""
        category = self.env["stock.storage.category"].create(
            {"name": "Position %s" % rule, "allow_new_product": rule}
        )
        self.env["stock.storage.category.capacity"].create(
            [
                {"storage_category_id": category.id, "package_type_id": ptype.id,
                 "quantity": 1}
                for ptype in self.pkg_euro | self.pkg_us
            ]
        )
        return self.Location.create(
            {
                "name": "Position %s" % rule,
                "usage": "internal",
                "location_id": self.zone.id,
                "wms_zone_category_id": self.cat_frozen.id,
                "storage_category_id": category.id,
            }
        )

    def _send(self, location, package=None):
        """Une ligne de mouvement ouverte amène 5 unités vers ``location``."""
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.source, 5.0
        )
        move = self.env["stock.move"].create(
            {
                "product_id": self.product.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product.uom_id.id,
                "location_id": self.source.id,
                "location_dest_id": location.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.state, "assigned")
        move.move_line_ids.write(
            {
                "location_dest_id": location.id,
                "result_package_id": package.id if package else False,
            }
        )
        self.env.flush_all()
        return move.move_line_ids

    def _warning(self, location, pallet, package=None, exclude_ids=()):
        warning = self.Engine.wms_capacity_warning(
            location, self.product, 5.0, package=package, pallet=pallet,
            exclude_ids=exclude_ids,
        )
        return (warning or {}).get("message", "")

    def _assert_occupied_for_us_pallet(self, location):
        self.assertNotIn(
            location, self.Engine.suggest_locations(self.us_pallet, limit=10)
        )
        self.assertIn(AWAITED_REASON, self._warning(location, self.us_pallet))
        self.assertIn(AWAITED_REASON, self.Engine.explain(self.us_pallet, location))

    def test_euro_pallet_on_its_way_occupies_an_empty_only_position(self):
        """Une palette Euro en route : la palette US n'y est ni proposée ni
        admise sans avertissement."""
        location = self._position()
        self.env.flush_all()
        self.assertIn(location, self.Engine.suggest_locations(self.us_pallet, limit=10))
        self.assertFalse(self._warning(location, self.us_pallet))
        euro = self.env["stock.package"].create(
            {"name": "EURO-EN-ROUTE", "package_type_id": self.pkg_euro.id}
        )
        self._pallet(self.dim_euro, euro)
        self._send(location, euro)
        # Le préfiltre SQL l'écartait déjà de la proposition : l'état de
        # remplissage n'est plus « vide » dès qu'une ligne arrive.
        self.assertEqual(location.fill_state, "being_filled")
        self._assert_occupied_for_us_pallet(location)

    def test_announced_pallet_without_typed_package_occupies_it(self):
        """Une palette annoncée sans colis typé, ou sans colis du tout, occupe
        aussi la position."""
        untyped = self._position()
        self._send(untyped, self.env["stock.package"].create({"name": "LISTING"}))
        self._assert_occupied_for_us_pallet(untyped)
        no_package = self._position()
        self._send(no_package)
        self._assert_occupied_for_us_pallet(no_package)

    def test_the_pallet_on_its_way_stays_welcome_at_its_destination(self):
        """La palette en route elle-même, ou sa ligne, ne se bloque pas."""
        location = self._position()
        euro = self.env["stock.package"].create(
            {"name": "EURO-ELLE-MEME", "package_type_id": self.pkg_euro.id}
        )
        pallet = self._pallet(self.dim_euro, euro)
        self._send(location, euro)
        self.assertFalse(self._warning(location, pallet))
        self.assertFalse(self._warning(location, pallet, package=euro))
        self.assertNotIn(AWAITED_REASON, self.Engine.explain(pallet, location))
        # Sans colis, la ligne en cours de saisie est exclue par son id.
        bare = self._position()
        line = self._send(bare)
        self.assertFalse(self._warning(bare, self._pallet(self.dim_euro), exclude_ids=line.ids))

    def test_a_pallet_repacked_from_mine_still_occupies_it(self):
        """La ligne qui reconditionne ma palette dans un autre colis amène une
        autre palette : elle occupe la position."""
        location = self._position()
        mine = self.env["stock.package"].create(
            {"name": "EURO-SOURCE", "package_type_id": self.pkg_euro.id}
        )
        pallet = self._pallet(self.dim_euro, mine)
        line = self._send(location)
        other = self.env["stock.package"].create({"name": "AUTRE-COLIS"})
        # Écrit en base : seule la lecture des deux colis par le moteur compte,
        # pas la réservation qu'un write recalculerait.
        self.env.cr.execute(
            "UPDATE stock_move_line SET package_id = %s, result_package_id = %s"
            " WHERE id = %s",
            (mine.id, other.id, line.id),
        )
        self.env.invalidate_all()
        self.assertIn(AWAITED_REASON, self._warning(location, pallet, package=mine))

    def test_another_company_pallet_on_its_way_still_occupies_it(self):
        """La ligne d'une autre société, cachée à l'opérateur, occupe aussi la
        position partagée."""
        location = self._position()
        line = self._send(location)
        other = self.env["res.company"].create({"name": "Société B (vide)"})
        self.env.cr.execute(
            "UPDATE stock_move_line SET company_id = %s WHERE id = %s",
            (other.id, line.id),
        )
        self.env.invalidate_all()
        company = self.env.company
        operator = self.env["res.users"].create(
            {
                "name": "Opérateur société A",
                "login": "operateur_vide_a",
                "company_id": company.id,
                "company_ids": [(6, 0, company.ids)],
                "group_ids": [(4, self.env.ref("stock.group_stock_user").id)],
            }
        )
        engine = self.Engine.with_user(operator).with_context(
            allowed_company_ids=company.ids
        )
        self.assertFalse(
            self.env["stock.move.line"]
            .with_user(operator)
            .with_context(allowed_company_ids=company.ids)
            .search([("id", "=", line.id)]),
            "la ligne de la société B est cachée à l'opérateur",
        )
        warning = engine.wms_capacity_warning(
            location, self.product, 5.0, pallet=self.us_pallet
        )
        self.assertIn(AWAITED_REASON, (warning or {}).get("message", ""))

    def test_mixed_position_is_not_affected(self):
        """Une catégorie « mixed » garde le décompte par format seul."""
        location = self._position(rule="mixed")
        euro = self.env["stock.package"].create(
            {"name": "EURO-MIXTE", "package_type_id": self.pkg_euro.id}
        )
        self._pallet(self.dim_euro, euro)
        self._send(location, euro)
        self.assertIn(location, self.Engine.suggest_locations(self.us_pallet, limit=10))
        self.assertFalse(self._warning(location, self.us_pallet))
