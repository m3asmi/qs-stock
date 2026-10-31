# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une ligne de listing ne passe pas au listing d'une société où l'utilisateur
ne travaille pas.

En Odoo 20, la règle des sociétés ne filtre qu'avant l'écriture, et
``check_company`` sur ``listing_id`` ne contrôle rien ici : la société de la
ligne suit celle de son listing, les deux restent donc toujours d'accord.
"""

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import tagged

from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase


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
