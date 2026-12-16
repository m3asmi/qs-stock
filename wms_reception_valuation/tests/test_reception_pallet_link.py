# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La réception et ses palettes se voient l'une l'autre.

Une réception entrante montre ses palettes par un bouton intelligent, et la
palette ramène à sa réception de la même façon : le lien picking_id existait,
mais il n'apparaissait que dans un onglet de la réception, masqué tant qu'il
était vide, et comme un champ parmi les dates sur la palette.
"""
from lxml import etree

from odoo.tests.common import TransactionCase, tagged


# Odoo 20 place une classe sans étiquette en post_install, où la vue de recherche
# principale de wms_dashboard (nom avant celui de wms_pallet) devient la vue par
# défaut des palettes ; at_install garde la position de 19.0 : la vue de ce module.
@tagged("at_install", "-post_install")
class TestReceptionPalletLink(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client Lien"})
        category_vals = {"name": "PEC lien"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_LINK"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produit lien",
                "type": "consu",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        picking_type_in = cls.env["stock.picking.type"].search(
            [("warehouse_id", "=", warehouse.id), ("code", "=", "incoming")],
            limit=1,
        )
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": picking_type_in.id,
                "location_id": cls.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": cls.env.ref("stock.stock_location_stock").id,
                "wms_valeur_declaree": 0.0,
            }
        )
        cls.pallets = cls.env["wms.pallet"].create(
            [
                {
                    "owner_id": cls.owner.id,
                    "product_id": cls.product.id,
                    "sanitary_category_id": cls.category.id,
                    "carton_qty": 1,
                    "dimension_id": cls.dimension.id,
                    "picking_id": cls.picking.id,
                }
                for _i in range(2)
            ]
        )

    def _button_names(self, model, view_type="form"):
        arch = etree.fromstring(self.env[model].get_view(view_type=view_type)["arch"])
        return set(arch.xpath("//div[@name='button_box']//button/@name"))

    def test_reception_counts_and_opens_its_pallets(self):
        self.assertEqual(self.picking.wms_pallet_count, 2)
        action = self.picking.action_view_wms_pallets()
        self.assertEqual(action["res_model"], "wms.pallet")
        self.assertEqual(
            self.env["wms.pallet"].search(action["domain"]), self.pallets
        )
        self.assertEqual(action["context"].get("default_picking_id"), self.picking.id)

    def test_pallet_opens_its_reception(self):
        action = self.pallets[0].action_view_reception()
        self.assertEqual(action["res_model"], "stock.picking")
        self.assertEqual(action["res_id"], self.picking.id)
        self.assertEqual(action["view_mode"], "form")

    def test_both_forms_carry_the_smart_button(self):
        self.assertIn("action_view_wms_pallets", self._button_names("stock.picking"))
        self.assertIn("action_view_reception", self._button_names("wms.pallet"))

    def test_pallet_list_can_search_and_group_by_reception(self):
        arch = etree.fromstring(
            self.env["wms.pallet"].get_view(view_type="search")["arch"]
        )
        self.assertTrue(arch.xpath("//field[@name='picking_id']"))
        self.assertTrue(
            arch.xpath("//filter[contains(@context, \"'group_by': 'picking_id'\")]")
        )
        list_arch = etree.fromstring(
            self.env["wms.pallet"].get_view(view_type="list")["arch"]
        )
        self.assertTrue(list_arch.xpath("//field[@name='picking_id'][@optional]"))
