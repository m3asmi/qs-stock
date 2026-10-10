# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Pas de livraison négative (décision du 9 octobre 2026).

Installer les sorties installe ``stock_no_negative``. Une palette refuse déjà
qu'on en sorte plus de cartons qu'elle n'en porte (``wms_pallet``) ; la règle
couvre le reste : une sortie directe, par dérogation motivée d'un coordinateur,
sur un stock hors palette. Elle ne joue en test que sous le contexte
``test_stock_no_negative`` (voir ``stock_no_negative/models/stock_quant.py``) :
la validation le passe ici, comme les tests du module.
"""

from odoo.exceptions import ValidationError
from odoo.tests.common import new_test_user, tagged

from .common import HEADER, OutboundRequestCase


# Même position que TestOutboundFlow : avant les gardes des modules installés
# après celui-ci.
@tagged("at_install", "-post_install")
class TestNoNegativeStock(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.coordinator = new_test_user(
            cls.env,
            login="coordinateur_noneg",
            groups="stock.group_stock_user,"
            "wms_security.group_coordinateur_logistique",
        )
        cls.product_n = cls._make_product("Article N 109", "PN-109")
        cls.quants = cls.env["stock.quant"]
        # Cinquante cartons d'Alpha hors palette.
        cls.quants._update_available_quantity(
            cls.product_n, cls.shelf, 50, owner_id=cls.alpha
        )
        # Une palette d'Alpha dont le stock porte son client, comme après une
        # réception : le bon d'une demande réserve ce stock-là.
        cls.product_p = cls._make_product("Article P 109", "PP-109")
        package = cls.env["stock.package"].create({"name": "PACK-109-P"})
        cls.quants._update_available_quantity(
            cls.product_p, cls.shelf, 50, package_id=package, owner_id=cls.alpha
        )
        cls.pallet_p = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.alpha.id,
                "product_id": cls.product_p.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 50,
                "dimension_id": cls.dimension.id,
                "package_id": package.id,
            }
        )
        cls.pallet_p.state = "stored"

    def _validate(self, picking, **context):
        picking.move_ids.picked = True
        picking.with_context(
            test_stock_no_negative=True, skip_backorder=True, **context
        ).button_validate()

    def _stock(self, product):
        return sum(
            self.quants.search(
                [
                    ("product_id", "=", product.id),
                    ("location_id", "=", self.shelf.id),
                    ("owner_id", "=", self.alpha.id),
                ]
            ).mapped("quantity")
        )

    def _direct_delivery_beyond_the_stock(self):
        """Sortie directe de soixante cartons, par la dérogation d'un
        coordinateur, sur un stock d'Alpha qui en compte cinquante."""
        picking = (
            self.env["stock.picking"]
            .with_user(self.coordinator)
            .create(
                {
                    "picking_type_id": self.picking_type_out.id,
                    "partner_id": self.alpha.id,
                    "owner_id": self.alpha.id,
                    "location_id": self.shelf.id,
                    "location_dest_id": self.customer_loc.id,
                    "wms_direct_delivery_reason": "Camion client déjà à quai",
                    "move_ids": [
                        (
                            0,
                            0,
                            {
                                "product_id": self.product_n.id,
                                "uom_id": self.product_n.uom_id.id,
                                "product_uom_qty": 60,
                                "location_id": self.shelf.id,
                                "location_dest_id": self.customer_loc.id,
                            },
                        )
                    ],
                }
            )
        )
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.move_line_ids.quantity = 60
        return picking

    def test_rule_comes_with_the_outbound_modules(self):
        module = self.env["ir.module.module"].search(
            [("name", "=", "stock_no_negative")]
        )
        self.assertEqual(module.state, "installed")

    def test_direct_delivery_beyond_the_stock_is_refused(self):
        picking = self._direct_delivery_beyond_the_stock()
        with self.assertRaisesRegex(ValidationError, "would become negative"):
            self._validate(picking)
        self.assertEqual(self._stock(self.product_n), 50)

    def test_the_bypass_key_is_ignored_for_a_user(self):
        """Un appel distant peut poser la clé qui saute la règle : seul le
        superutilisateur la garde."""
        picking = self._direct_delivery_beyond_the_stock()
        with self.assertRaisesRegex(ValidationError, "would become negative"):
            self._validate(picking, skip_negative_qty_check=True)
        self.assertEqual(self._stock(self.product_n), 50)

    def test_outbound_of_a_whole_pallet_passes(self):
        request = self._make_request(owner=self.alpha)
        rows = [list(HEADER)] + [
            ["REF-P", "PP-109", "Article P 109", 50, "carton", "", "", ""]
        ]
        self._import(request, rows)
        picking = request.action_generate_picking()
        picking.action_assign()
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(self._stock(self.product_p), 0)
