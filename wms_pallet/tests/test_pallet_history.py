# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Historique de la palette : un bouton de sa fiche ouvre les mouvements de son colis.

CDC client §3.3 : « Chaque palette doit disposer d'un identifiant unique […] avec
historique complet des mouvements. » Les mouvements existaient (lignes de
mouvement du colis) mais aucun écran de la palette ne les ouvrait.
"""

from lxml import etree

from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged


@tagged("at_install", "-post_install")
class TestPalletHistory(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = new_test_user(
            cls.env, "wms_history_operator", groups="stock.group_stock_user"
        )
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.chamber = cls.env["stock.location"].create(
            {"name": "Chambre Historique", "usage": "internal", "location_id": cls.stock.id}
        )
        category_vals = {"name": "Catégorie historique"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_HISTORY"
        category = cls.env["wms.zone.category"].create(category_vals)
        product_vals = {"name": "Article historique", "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            product_vals["wms_zone_category_id"] = category.id
        cls.product = cls.env["product.product"].create(product_vals)
        cls.owner = cls.env["res.partner"].create({"name": "Client historique"})
        cls.package = cls.env["stock.package"].create({"name": "PACK-HISTORIQUE"})
        cls.other_package = cls.env["stock.package"].create({"name": "PACK-VOISIN"})
        dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "carton_qty": 10,
                "dimension_id": dimension.id,
                "package_id": cls.package.id,
            }
        )
        cls.bare_pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "carton_qty": 5,
                "dimension_id": dimension.id,
            }
        )
        cls.arrival = cls._done_move(cls.stock, False, cls.package)
        cls.putaway = cls._done_move(cls.chamber, cls.package, cls.package, cls.stock)
        cls.neighbour = cls._done_move(cls.stock, False, cls.other_package)
        cls.loose = cls._done_move(cls.stock, False, False)
        # Sortie : le colis est la source seule, la ligne n'a pas de colis d'arrivée.
        cls.shipment = cls._done_move(
            cls.env.ref("stock.stock_location_customers"), cls.package, False, cls.chamber
        )

    @classmethod
    def _done_move(cls, dest, package, result_package, source=None):
        source = source or cls.env.ref("stock.stock_location_suppliers")
        move = cls.env["stock.move"].create(
            {
                "product_id": cls.product.id,
                "product_uom_qty": 10,
                "location_id": source.id,
                "location_dest_id": dest.id,
                "restrict_partner_id": cls.owner.id,
            }
        )
        move._action_confirm()
        move.move_line_ids.unlink()
        cls.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "product_id": cls.product.id,
                "quantity": 10,
                "location_id": source.id,
                "location_dest_id": dest.id,
                "package_id": package.id if package else False,
                "result_package_id": result_package.id if result_package else False,
                "owner_id": cls.owner.id,
            }
        )
        move.picked = True
        move._action_done()
        return move.move_line_ids

    def _history_lines(self, pallet, user=None):
        action = pallet.with_user(user or self.env.user).action_view_history()
        lines = self.env["stock.move.line"].with_user(user or self.env.user).search(
            action["domain"]
        )
        return action, lines

    def test_history_lists_the_pallet_package_moves_only(self):
        """Arrivée dans le colis et rangement du colis : oui ; le colis voisin : non."""
        action, lines = self._history_lines(self.pallet, self.operator)
        self.assertEqual(action["res_model"], "stock.move.line")
        self.assertEqual(lines, self.arrival | self.putaway | self.shipment)
        self.assertNotIn(self.neighbour, lines)
        self.assertEqual(action["context"].get("search_default_done"), 1)
        self.assertFalse(action["context"].get("create", True))

    def test_history_list_is_oldest_first(self):
        action, _lines = self._history_lines(self.pallet)
        list_view = dict((mode, view) for view, mode in action["views"])["list"]
        arch = self.env["stock.move.line"].get_views([(list_view, "list")])["views"][
            "list"
        ]["arch"]
        self.assertEqual(
            etree.fromstring(arch).get("default_order"), "date asc, id asc"
        )

    def test_history_button_hidden_without_package(self):
        arch = self.env["wms.pallet"].get_views([(False, "form")])["views"]["form"]["arch"]
        buttons = etree.fromstring(arch).xpath(
            "//div[@name='button_box']/button[@name='action_view_history']"
        )
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].get("invisible"), "not package_id")
        # Appelée quand même, l'action ne liste pas les lignes sans colis.
        _action, lines = self._history_lines(self.bare_pallet)
        self.assertFalse(lines)


@tagged("post_install", "-at_install")
class TestPalletFormButtonBox(TransactionCase):
    def test_single_button_box_on_pallet_form(self):
        """Les boutons des autres modules rejoignent la boîte de wms_pallet."""
        arch = self.env["wms.pallet"].get_views([(False, "form")])["views"]["form"]["arch"]
        boxes = etree.fromstring(arch).xpath("//div[@name='button_box']")
        self.assertEqual(len(boxes), 1)
        self.assertTrue(boxes[0].xpath("button[@name='action_view_history']"))
        if "picking_id" in self.env["wms.pallet"]._fields:
            # wms_reception_valuation installé : son bouton Réception est dans la boîte.
            self.assertTrue(boxes[0].xpath("button[@name='action_view_reception']"))
