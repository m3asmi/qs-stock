# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une palette ne reçoit que son article, à son client.

Règle « 1 palette = 1 client + 1 article ». Un transfert interne qui désignait
le colis d'une palette comme destination y glissait les cartons d'un autre
client ou d'un autre article ; ces cartons gonflaient ensuite le résiduel de la
palette.
"""

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged("at_install", "-post_install")
class TestPalletContent(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if "tier.definition" in cls.env:
            cls.env["tier.definition"].search(
                [("model_id.model", "=", "stock.picking")]
            ).unlink()
        cls.internal_type = cls.env.ref("stock.picking_type_internal")
        if "wms_scan_required" in cls.internal_type._fields:
            cls.internal_type.wms_scan_required = False
        cls.alpha = cls.env["res.partner"].create({"name": "Client Alpha contenu"})
        cls.gamma = cls.env["res.partner"].create({"name": "Client Gamma contenu"})
        category_vals = {"name": "PEC contenu"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_CONTENT"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.shelf = cls.env["stock.location"].create(
            {"name": "Allée contenu", "usage": "internal", "location_id": cls.stock.id}
        )
        cls.product_a = cls._product("Article A contenu")
        cls.product_b = cls._product("Article B contenu")
        cls.product_shared = cls._product("Article partagé contenu")
        cls.alpha_pallet_a = cls._pallet(cls.product_a, 50, cls.alpha, "A00")
        cls.gamma_pallet_b = cls._pallet(cls.product_b, 40, cls.gamma, "B00")
        cls.alpha_shared = cls._pallet(cls.product_shared, 30, cls.alpha, "SA")

    @classmethod
    def _product(cls, name):
        vals = {"name": name, "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            vals["wms_zone_category_id"] = cls.category.id
        return cls.env["product.product"].create(vals)

    @classmethod
    def _pallet(cls, product, carton_qty, owner, name, quant_owner=True, location=None):
        """Comme à la réception : les quants portent le client de la palette
        (``quant_owner=False`` : stock antérieur aux règles de propriétaire)."""
        package = cls.env["stock.package"].create({"name": "PACK-CONTENU-%s" % name})
        cls.env["stock.quant"].create(
            {
                "product_id": product.id,
                "location_id": (location or cls.shelf).id,
                "quantity": carton_qty,
                "package_id": package.id,
                "owner_id": owner.id if quant_owner else False,
            }
        )
        pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": owner.id,
                "product_id": product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": carton_qty,
                "dimension_id": cls.dimension.id,
                "package_id": package.id,
            }
        )
        pallet.state = "stored"
        return pallet

    def _internal_into_package(self, product, qty, dest_package, source=None):
        source = source or self.shelf
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.internal_type.id,
                "location_id": source.id,
                "location_dest_id": self.shelf.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "product_uom_qty": qty,
                "location_id": source.id,
                "location_dest_id": self.shelf.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.move_ids.quantity, qty)
        picking.move_line_ids.write({"result_package_id": dest_package.id})
        return picking

    def _validate(self, picking):
        picking.move_ids.picked = True
        return picking.with_context(skip_backorder=True).button_validate()

    def _package_quants(self, pallet):
        return self.env["stock.quant"].search(
            [
                ("package_id", "=", pallet.package_id.id),
                ("location_id.usage", "=", "internal"),
            ]
        )

    def test_marchandise_d_un_autre_client_refusee_dans_la_palette(self):
        """Les cartons de Gamma mis dans la palette d'Alpha deviendraient
        ceux d'Alpha."""
        picking = self._internal_into_package(
            self.product_b, 10, self.alpha_pallet_a.package_id
        )
        with self.assertRaisesRegex(UserError, "Pallet"):
            self._validate(picking)

    def test_cartons_refuses_restent_dans_la_palette_de_leur_client(self):
        """Le transfert refusé et annulé, les 40 cartons de Gamma restent dans
        sa palette, et celle d'Alpha ne porte que son article."""
        picking = self._internal_into_package(
            self.product_b, 10, self.alpha_pallet_a.package_id
        )
        with self.assertRaisesRegex(UserError, "Pallet"):
            self._validate(picking)
        picking.action_cancel()
        gamma_quants = self._package_quants(self.gamma_pallet_b)
        self.assertEqual(sum(gamma_quants.mapped("quantity")), 40)
        self.assertEqual(gamma_quants.owner_id, self.gamma)
        self.assertEqual(
            self._package_quants(self.alpha_pallet_a).product_id, self.product_a
        )

    def test_autre_article_refuse_dans_la_palette(self):
        picking = self._internal_into_package(
            self.product_shared, 10, self.alpha_pallet_a.package_id
        )
        with self.assertRaisesRegex(UserError, "Pallet"):
            self._validate(picking)

    def test_ligne_faite_corrigee_vers_une_palette_refusee(self):
        """Corriger après coup le colis de destination d'une ligne faite
        déplace du stock : le même contrôle s'applique."""
        picking = self._internal_into_package(
            self.product_b, 10, self.gamma_pallet_b.package_id
        )
        picking.move_line_ids.result_package_id = False
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        with self.assertRaisesRegex(UserError, "Pallet"):
            picking.move_line_ids.write(
                {"result_package_id": self.alpha_pallet_a.package_id.id}
            )

    def test_residuel_ne_compte_que_l_article_de_la_palette(self):
        """Un autre article égaré dans le colis ne compte pas comme un carton
        de la palette."""
        pallet = self.alpha_pallet_a
        quant_model = self.env["stock.quant"].sudo()
        quant_model._update_available_quantity(
            self.product_shared, self.shelf, 10, package_id=pallet.package_id,
            owner_id=self.alpha,
        )
        quant_model._update_available_quantity(
            self.product_a, self.shelf, -20, package_id=pallet.package_id,
            owner_id=self.alpha,
        )
        quants_a = self._package_quants(pallet).filtered(
            lambda quant: quant.product_id == self.product_a
        )
        self.assertEqual(sum(quants_a.mapped("quantity")), 30)
        pallet._wms_sync_from_quants(strict=False)
        self.assertEqual(
            pallet.residual_carton_qty,
            30,
            "pallet reads %s cartons of A for 30 really present"
            % pallet.residual_carton_qty,
        )

    def test_palette_entiere_deplacee_reste_permise(self):
        """Le colis entier qui change d'emplacement garde sa palette."""
        other = self.env["stock.location"].create(
            {"name": "Allée contenu 2", "usage": "internal", "location_id": self.stock.id}
        )
        package = self.alpha_pallet_a.package_id
        picking = self._internal_into_package(self.product_a, 50, package)
        picking.move_line_ids.location_dest_id = other
        self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, other)

    def _old_pallet(self, owner, name, product, location):
        """Palette du client dont les quants n'ont pas de propriétaire."""
        return self._pallet(
            product, 20, owner, name, quant_owner=False, location=location
        )

    def _old_setup(self):
        product = self._product("Article ancien contenu")
        bay = self.env["stock.location"].create(
            {"name": "Allée ancienne", "usage": "internal", "location_id": self.stock.id}
        )
        target = self._pallet(product, 30, self.alpha, "A-TARGET")
        return product, bay, target

    def test_stock_sans_proprietaire_d_une_palette_du_client_entre_chez_lui(self):
        """Les quants d'une palette d'Alpha sans propriétaire (données d'avant
        les règles) sont à Alpha : ils rejoignent une autre palette d'Alpha."""
        product, bay, target = self._old_setup()
        self._old_pallet(self.alpha, "A-OLD", product, bay)
        picking = self._internal_into_package(
            product, 10, target.package_id, source=bay
        )
        self._validate(picking)
        self.assertEqual(picking.state, "done")

    def test_stock_sans_proprietaire_d_une_palette_d_un_autre_client_refuse(self):
        product, bay, target = self._old_setup()
        self._old_pallet(self.gamma, "G-OLD", product, bay)
        picking = self._internal_into_package(
            product, 10, target.package_id, source=bay
        )
        with self.assertRaisesRegex(UserError, "Pallet"):
            self._validate(picking)

    def test_stock_libre_sans_proprietaire_refuse_dans_la_palette(self):
        """Du stock libre sans propriétaire n'est à aucun client : il n'entre
        dans la palette d'aucun."""
        product, bay, target = self._old_setup()
        self.env["stock.quant"].create(
            {"product_id": product.id, "location_id": bay.id, "quantity": 10}
        )
        picking = self._internal_into_package(
            product, 10, target.package_id, source=bay
        )
        with self.assertRaisesRegex(UserError, "Pallet"):
            self._validate(picking)
