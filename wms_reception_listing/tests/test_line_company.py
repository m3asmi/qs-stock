# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une ligne de listing ne passe pas au listing d'une société où l'utilisateur
ne travaille pas.

En Odoo 20, la règle des sociétés ne filtre qu'avant l'écriture, et
``check_company`` sur ``listing_id`` ne contrôle rien ici : la société de la
ligne suit celle de son listing, les deux restent donc toujours d'accord.
"""

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form
from odoo.tests.common import tagged

from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase, make_csv


@tagged("post_install", "-at_install")
class TestListingLineCompany(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B listing"})
        Listing = cls.env["wms.reception.listing"]
        cls.listing_a, cls.listing_a2, cls.listing_b = Listing.create(
            [
                {"owner_id": cls.owner.id, "company_id": company.id}
                for company in (cls.company_a, cls.company_a, cls.company_b)
            ]
        )
        cls.line_a = cls._guarded(cls.env["wms.reception.listing.line"]).create(
            {"listing_id": cls.listing_a.id, "client_ref": "CO-1", "quantity": 10}
        )
        cls.operator_a = cls.env["res.users"].create(
            {
                "name": "Magasinier société A",
                "login": "listing_line_company_operator_a",
                "company_id": cls.company_a.id,
                "company_ids": [Command.set(cls.company_a.ids)],
                "group_ids": [Command.set(cls.env.ref("stock.group_stock_user").ids)],
            }
        )

    @staticmethod
    def _guarded(model):
        """La capacité serveur de l'assistant d'import, seule à créer des lignes."""
        return model.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})

    def test_line_cannot_be_moved_to_a_listing_of_another_company(self):
        self.assertEqual(self.line_a.state, "valid")
        with self.assertRaises(AccessError):
            self.line_a.with_user(self.operator_a).write({"listing_id": self.listing_b.id})
        self.assertEqual(self.line_a.listing_id, self.listing_a)
        Line = self._guarded(self.env["wms.reception.listing.line"].with_user(self.operator_a))
        with self.assertRaises(AccessError):
            Line.create({"listing_id": self.listing_b.id, "client_ref": "CO-2"})
        self.assertFalse(self.listing_b.line_ids)

    def test_line_company_cannot_be_written_directly(self):
        """Le champ lié en lecture seule n'a pas d'inverse : une société écrite
        directement serait gardée sans toucher au listing."""
        line = self.line_a.with_user(self.operator_a)
        with self.assertRaises(AccessError):
            self._guarded(line).write({"company_id": self.company_b.id})
        self.assertEqual(self.line_a.company_id, self.company_a)
        Line = self._guarded(self.env["wms.reception.listing.line"].with_user(self.operator_a))
        # À la création, la société passée ne l'emporte pas sur le listing.
        created = Line.create(
            {
                "listing_id": self.listing_a.id,
                "client_ref": "CO-4",
                "company_id": self.company_b.id,
            }
        )
        created.invalidate_recordset(["company_id"])
        self.assertEqual(created.company_id, self.company_a)
        # La même société que le listing passe.
        self._guarded(line).write({"company_id": self.company_a.id})

    def test_line_moves_between_listings_of_its_company(self):
        self.line_a.with_user(self.operator_a).write({"listing_id": self.listing_a2.id})
        self.assertEqual(self.line_a.listing_id, self.listing_a2)
        Line = self._guarded(self.env["wms.reception.listing.line"].with_user(self.operator_a))
        line = Line.create({"listing_id": self.listing_a.id, "client_ref": "CO-3"})
        self.assertEqual(line.company_id, self.company_a)

    def test_superuser_moves_a_line_to_a_listing_of_another_company(self):
        self.line_a.write({"listing_id": self.listing_b.id})
        self.assertEqual(self.line_a.company_id, self.company_b)


@tagged("post_install", "-at_install")
class TestListingLineRelatedCompany(ReceptionListingCase):
    """Une ligne ne porte ni article ni lot d'une autre société que la sienne ;
    un article partagé (sans société) et un lot de sa société restent acceptés."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B article"})
        guard = {SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        cls.listing_a = cls.env["wms.reception.listing"].with_context(**guard).create(
            {"owner_id": cls.owner.id, "company_id": cls.company_a.id, "state": "analyzed"}
        )
        cls.product_of_b = cls.env["product.product"].create(
            {
                "name": "Article société B",
                "default_code": "PB-ONLY",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
                "company_id": cls.company_b.id,
            }
        )
        cls.lot_of_b, cls.lot_of_a = cls.env["stock.lot"].create(
            [
                {"name": name, "product_id": cls.product_a.id, "company_id": company.id}
                for name, company in (("LOT-B", cls.company_b), ("LOT-A", cls.company_a))
            ]
        )
        cls.Line = cls.env["wms.reception.listing.line"].with_context(**guard)
        # Une ligne rejetée d'un listing analysé : la seule qui se corrige.
        cls.rejected = cls.Line.create(
            {
                "listing_id": cls.listing_a.id,
                "client_ref": "RC-1",
                "product_ref": "PA-001",
                "quantity": 1,
                "state": "rejected",
            }
        )

    def _new_line(self, **values):
        return self.Line.create(
            dict({"listing_id": self.listing_a.id, "client_ref": "RC-2", "quantity": 1}, **values)
        )

    def test_create_refuses_a_product_of_another_company(self):
        with self.assertRaises(UserError):
            self._new_line(product_id=self.product_of_b.id)

    def test_create_refuses_a_lot_of_another_company(self):
        with self.assertRaises(UserError):
            self._new_line(product_id=self.product_a.id, lot_id=self.lot_of_b.id)

    def test_write_refuses_a_product_or_lot_of_another_company(self):
        with self.assertRaises(UserError):
            self.rejected.write({"product_id": self.product_of_b.id})
        with self.assertRaises(UserError):
            self.rejected.write({"product_id": self.product_a.id, "lot_id": self.lot_of_b.id})
        self.assertFalse(self.rejected.product_id)
        self.assertFalse(self.rejected.lot_id)

    def test_shared_product_and_own_company_lot_are_accepted(self):
        self.assertFalse(self.product_a.company_id)
        line = self._new_line(product_id=self.product_a.id, lot_id=self.lot_of_a.id)
        self.assertEqual(line.company_id, self.company_a)
        self.rejected.write({"product_id": self.product_a.id, "lot_id": self.lot_of_a.id})
        self.assertEqual(self.rejected.lot_id, self.lot_of_a)


@tagged("post_install", "-at_install")
class TestListingImportOtherCompanyProduct(ReceptionListingCase):
    """Un magasinier des sociétés A et B importe dans un listing de A : l'article
    qui n'existe qu'en B est inconnu de ce listing, sa ligne est rejetée comme un
    article inconnu, les autres lignes passent ; l'import ne tombe pas en entier."""

    HEADER = ["client_ref", "product_ref", "quantity", "pallet_ref", "cartons/palette"]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B import"})
        cls.product_of_b = cls.env["product.product"].create(
            {
                "name": "Article société B",
                "default_code": "PB-ONLY",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
                "company_id": cls.company_b.id,
            }
        )
        cls.operator_ab = cls.env["res.users"].create(
            {
                "name": "Magasinier sociétés A et B",
                "login": "listing_import_operator_ab",
                "company_id": cls.company_a.id,
                "company_ids": [Command.set((cls.company_a | cls.company_b).ids)],
                "group_ids": [Command.set(cls.env.ref("stock.group_stock_user").ids)],
            }
        )
        cls.op_env = cls.env(
            user=cls.operator_ab,
            context=dict(
                cls.env.context,
                allowed_company_ids=[cls.company_a.id, cls.company_b.id],
            ),
        )

    def _assert_other_company_line_rejected(self, listing, line):
        self.assertEqual(line.state, "rejected")
        self.assertFalse(line.product_id)
        self.assertTrue(line.rejection_reason.startswith("unknown_product:"))
        self.assertIn("PB-ONLY", line.rejection_reason)
        self.assertEqual(listing.unknown_product_count, 1)

    def test_import_rejects_a_product_of_another_company_as_unknown(self):
        self.assertIn(self.product_of_b, self.op_env["product.product"].search([]))
        wizard = self.op_env["wms.reception.listing.import"].create(
            {
                "owner_id": self.owner.id,
                "company_id": self.company_a.id,
                "file": make_csv(
                    [
                        self.HEADER,
                        ["IC-1", "PA-001", 5, "PAL-IC1", 5],
                        ["IC-2", "PB-ONLY", 5, "PAL-IC2", 5],
                        ["IC-3", "PB-002", 5, "PAL-IC3", 5],
                    ]
                ),
                "filename": "listing.csv",
            }
        )
        wizard.action_import()
        listing = wizard.listing_id
        self.assertEqual(listing.company_id, self.company_a)
        lines = listing.line_ids.sorted("sequence")
        self.assertEqual(lines.mapped("state"), ["valid", "rejected", "valid"])
        self.assertEqual(
            lines.mapped("product_id"), self.product_a | self.product_b
        )
        self._assert_other_company_line_rejected(listing, lines[1])

    def test_manual_entry_rejects_a_product_of_another_company_as_unknown(self):
        form = Form(self.op_env["wms.reception.listing"])
        form.owner_id = self.owner
        listing = form.save()
        self.assertEqual(listing.company_id, self.company_a)
        for client_ref, product_ref in (("ME-1", "PA-001"), ("ME-2", "PB-ONLY")):
            action = listing.action_open_line_add_wizard()
            wizard = Form(listing.env[action["res_model"]].with_context(**action["context"]))
            wizard.client_ref = client_ref
            wizard.product_ref = product_ref
            wizard.quantity = 5
            wizard.save().action_add()
        lines = listing.line_ids.sorted("sequence")
        self.assertEqual(lines.mapped("state"), ["valid", "rejected"])
        self._assert_other_company_line_rejected(listing, lines[1])

    def test_requalification_keeps_a_product_of_another_company_unknown(self):
        wizard = self.op_env["wms.reception.listing.import"].create(
            {
                "owner_id": self.owner.id,
                "company_id": self.company_a.id,
                "file": make_csv(
                    [
                        self.HEADER,
                        ["RQ-1", "PA-001", 5, "PAL-RQ1", 5],
                        ["RQ-2", "ZZ-404", 5, "PAL-RQ2", 5],
                    ]
                ),
                "filename": "listing.csv",
            }
        )
        wizard.action_import()
        listing = wizard.listing_id
        self.assertEqual(listing.state, "analyzed")
        rejected = listing.line_ids.filtered(lambda line: line.state == "rejected")
        self.assertEqual(rejected.client_ref, "RQ-2")
        # Corrigée vers un article qui n'existe qu'en société B.
        rejected.write({"product_ref": "PB-ONLY"})
        listing.action_requalify_rejected_lines()
        self._assert_other_company_line_rejected(listing, rejected)

    def test_line_with_a_product_of_its_company_cannot_move_to_another_company(self):
        """La ligne déplacée prend la société de son nouveau listing : son
        article, de l'ancienne société seule, y est contrôlé de nouveau."""
        product_of_a = self.env["product.product"].create(
            {
                "name": "Article société A",
                "default_code": "PA-ONLY",
                "is_storable": True,
                "wms_zone_category_id": self.category.id,
                "company_id": self.company_a.id,
            }
        )
        guard = {SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        listing_a, listing_b = self.env["wms.reception.listing"].with_context(**guard).create(
            [
                {"owner_id": self.owner.id, "company_id": company.id, "state": "analyzed"}
                for company in (self.company_a, self.company_b)
            ]
        )
        line = self.env["wms.reception.listing.line"].with_context(**guard).create(
            {
                "listing_id": listing_a.id,
                "client_ref": "MV-1",
                "product_ref": "PA-ONLY",
                "product_id": product_of_a.id,
                "quantity": 1,
            }
        )
        with self.assertRaises(UserError):
            line.with_env(self.op_env).write({"listing_id": listing_b.id})
        self.assertEqual(line.listing_id, listing_a)
        self.assertEqual(line.company_id, self.company_a)
