# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Vider le colis d'une palette reçue hors d'un transfert : un responsable seul.

Décision du 20 octobre 2026. Déballer le colis (``stock.package.unpack``) ou en
déplacer les quants sans lui (``stock.quant.move_quants``, déballés ou vers un
autre colis) laisse la marchandise en stock mais hors de la palette : relue
épuisée, la palette porte une date de sortie et quitte la facture des mois
suivants. Les transferts (livraison, transfert interne, reconditionnement)
restent ouverts à l'opérateur.
"""

from odoo.exceptions import AccessError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase, tagged


@tagged("at_install", "-post_install")
class TestPalletUnpack(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "tier.definition" in cls.env:
            cls.env["tier.definition"].search(
                [("model_id.model", "=", "stock.picking")]
            ).unlink()
        cls.operator = new_test_user(
            cls.env, "wms_unpack_operator", groups="stock.group_stock_user"
        )
        cls.manager = new_test_user(
            cls.env, "wms_unpack_manager", groups="stock.group_stock_manager"
        )
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.other_loc = cls.env["stock.location"].create(
            {"name": "Chambre Déballage", "usage": "internal", "location_id": cls.stock.id}
        )
        category_vals = {"name": "Catégorie déballage"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_UNPACK"
        category = cls.env["wms.zone.category"].create(category_vals)
        product_vals = {"name": "Article déballage", "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            product_vals["wms_zone_category_id"] = category.id
        cls.product = cls.env["product.product"].create(product_vals)
        cls.owner = cls.env["res.partner"].create({"name": "Client déballage"})
        cls.package = cls.env["stock.package"].create({"name": "PACK-DEBALLAGE"})
        cls.env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": cls.stock.id,
                "quantity": 10,
                "package_id": cls.package.id,
            }
        )
        cls.pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "carton_qty": 10,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": cls.package.id,
                "state": "stored",
            }
        )

    def _assert_untouched(self):
        self.pallet.invalidate_recordset()
        self.assertEqual(self.pallet.state, "stored")
        self.assertEqual(self.pallet.residual_carton_qty, 10)
        self.assertEqual(sum(self.package.quant_ids.mapped("quantity")), 10)

    def test_operator_cannot_empty_a_pallet_outside_a_transfer(self):
        """Sonde : déballé, ou ses quants déplacés hors du colis, la palette
        était relue épuisée, sa marchandise toujours en stock."""
        plain = self.env["stock.package"].create(
            {"name": "Colis sans palette", "location_id": self.stock.id}
        )
        for label, unpack in (
            ("unpack", lambda: self.package.with_user(self.operator).unpack()),
            (
                "move_quants unpack",
                lambda: self.package.quant_ids.with_user(self.operator).move_quants(
                    unpack=True
                ),
            ),
            (
                "move_quants to a plain package",
                lambda: self.package.quant_ids.with_user(self.operator).move_quants(
                    package_dest_id=plain
                ),
            ),
        ):
            with self.subTest(path=label):
                with self.assertRaises(AccessError):
                    unpack()
                self._assert_untouched()

    def test_operator_still_relocates_the_whole_pallet(self):
        """Déplacé avec son colis, rien ne quitte la palette."""
        self.package.quant_ids.with_user(self.operator).move_quants(
            location_dest_id=self.other_loc
        )
        self.assertEqual(self.pallet.location_id, self.other_loc)
        self.assertEqual(self.pallet.state, "stored")
        self.assertEqual(self.pallet.residual_carton_qty, 10)

    def test_operator_still_takes_goods_out_through_a_transfer(self):
        """Un transfert interne qui prend des cartons hors du colis entame la
        palette, au nom de l'opérateur."""
        picking_type = self.env.ref("stock.picking_type_internal")
        picking = (
            self.env["stock.picking"]
            .with_user(self.operator)
            .create(
                {
                    "picking_type_id": picking_type.id,
                    "location_id": self.stock.id,
                    "location_dest_id": self.other_loc.id,
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product.id,
                                "product_uom_qty": 4,
                                "uom_id": self.product.uom_id.id,
                                "location_id": self.stock.id,
                                "location_dest_id": self.other_loc.id,
                            },
                        )
                    ],
                }
            )
        )
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.move_line_ids.write(
            {"quantity": 4, "package_id": self.package.id, "result_package_id": False}
        )
        picking.move_ids.picked = True
        picking._action_done()
        self.assertEqual(self.pallet.residual_carton_qty, 6)
        self.assertTrue(self.pallet.is_open)

    def test_stock_manager_unpacks_a_pallet(self):
        self.package.with_user(self.manager).unpack()
        self.assertFalse(self.package.quant_ids)
        self.assertEqual(self.pallet.state, "depleted")
