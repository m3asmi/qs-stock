# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une écriture ne fait pas passer une palette, ni une ligne de lot, dans une
société où l'utilisateur ne travaille pas.

En Odoo 20, la règle des sociétés ne filtre les enregistrements qu'avant
l'écriture : sans contrôle, une palette de A écrite avec la société B quitte
l'assiette facturable de A, et une ligne de lot passe sur une palette de B.
"""

from datetime import datetime

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase


# at_install : la règle de ce module seul, sans les gardes des modules
# installés après lui (comme test_traceability_alert).
@tagged("at_install", "-post_install")
class TestPalletCompanyMove(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B palettes"})
        cls.owner = cls.env["res.partner"].create({"name": "Client des deux sociétés"})
        category_vals = {"name": "Catégorie sociétés"}
        if "code" in cls.env["wms.zone.category"]._fields:
            category_vals["code"] = "TEST_COMPANY_MOVE"
        cls.category = cls.env["wms.zone.category"].create(category_vals)
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article sociétés",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        cls.pallet_a, cls.pallet_a2, cls.pallet_b = cls.env["wms.pallet"].create(
            [
                {
                    "owner_id": cls.owner.id,
                    "product_id": cls.product.id,
                    "sanitary_category_id": cls.category.id,
                    "carton_qty": 10,
                    "dimension_id": cls.dimension.id,
                    "reception_datetime": datetime(2026, 10, 1, 8, 0),
                    "company_id": company.id,
                }
                for company in (cls.company_a, cls.company_a, cls.company_b)
            ]
        )
        cls.line_a = cls.env["wms.pallet.lot"].create(
            {"pallet_id": cls.pallet_a.id, "carton_qty": 10}
        )
        cls.user_a = new_test_user(
            cls.env,
            login="pallet_company_move_a",
            groups="stock.group_stock_user",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )
        cls.user_ab = new_test_user(
            cls.env,
            login="pallet_company_move_ab",
            groups="stock.group_stock_user",
            company_id=cls.company_a.id,
            company_ids=[Command.set((cls.company_a | cls.company_b).ids)],
        )

    # ------------------------------------------------------------------
    # Palette
    # ------------------------------------------------------------------
    def test_pallet_cannot_be_moved_to_a_company_not_allowed(self):
        with self.assertRaises(AccessError):
            self.pallet_a.with_user(self.user_a).write({"company_id": self.company_b.id})
        self.assertEqual(self.pallet_a.company_id, self.company_a)

    def test_pallet_write_within_allowed_companies_is_accepted(self):
        self.pallet_a.with_user(self.user_a).write(
            {"company_id": self.company_a.id, "weight": 350.0}
        )
        self.assertEqual(self.pallet_a.weight, 350.0)
        # Une utilisatrice des deux sociétés corrige la société d'une palette.
        self.pallet_a.with_user(self.user_ab).with_context(
            allowed_company_ids=(self.company_a | self.company_b).ids
        ).write({"company_id": self.company_b.id})
        self.assertEqual(self.pallet_a.company_id, self.company_b)

    def _package_in_stock_of(self, company, name):
        """Un colis posé dans le stock de ``company`` : sa société est la sienne."""
        stock = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        ).lot_stock_id
        package = self.env["stock.package"].create({"name": name})
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": stock.id,
                "quantity": 10,
                "package_id": package.id,
            }
        )
        self.assertEqual(package.company_id, company)
        return package

    def test_pallet_cites_only_a_package_of_its_company(self):
        """Le colis donne son emplacement à la palette : une palette de A ne
        prend pas un colis rangé chez B, même écrite par le serveur."""
        package_b = self._package_in_stock_of(self.company_b, "PACK-SOCIETE-B")
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.pallet_a.write({"package_id": package_b.id})
        self.assertFalse(self.pallet_a.package_id)
        package_a = self._package_in_stock_of(self.company_a, "PACK-SOCIETE-A")
        self.pallet_a.write({"package_id": package_a.id})
        self.assertEqual(self.pallet_a.package_id, package_a)

    def test_superuser_moves_a_pallet_to_another_company(self):
        self.pallet_a.write({"company_id": self.company_b.id})
        self.assertEqual(self.pallet_a.company_id, self.company_b)

    # ------------------------------------------------------------------
    # Ligne de lot
    # ------------------------------------------------------------------
    def test_lot_line_cannot_be_put_on_a_pallet_of_another_company(self):
        Line = self.env["wms.pallet.lot"].with_user(self.user_a)
        with self.assertRaises(AccessError):
            self.line_a.with_user(self.user_a).write({"pallet_id": self.pallet_b.id})
        self.assertEqual(self.line_a.pallet_id, self.pallet_a)
        with self.assertRaises(AccessError):
            Line.create({"pallet_id": self.pallet_b.id, "carton_qty": 10})
        self.assertFalse(self.pallet_b.lot_line_ids)

    def test_lot_line_moves_between_pallets_of_its_company(self):
        self.line_a.with_user(self.user_a).write({"pallet_id": self.pallet_a2.id})
        self.assertEqual(self.line_a.pallet_id, self.pallet_a2)
        line = self.env["wms.pallet.lot"].with_user(self.user_a).create(
            {"pallet_id": self.pallet_a.id, "carton_qty": 10}
        )
        self.assertEqual(line.pallet_id, self.pallet_a)

    def test_superuser_puts_a_lot_line_on_a_pallet_of_another_company(self):
        self.line_a.write({"pallet_id": self.pallet_b.id})
        self.assertEqual(self.line_a.pallet_id, self.pallet_b)
