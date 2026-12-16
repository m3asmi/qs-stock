# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La recherche d'article partagée par les imports et la requalification :
code interne ou code-barres, jamais la désignation, et la société du
document quand l'appelant la donne."""

from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests.common import TransactionCase, tagged

from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase, make_xlsx


@tagged("post_install", "-at_install")
class TestProductLookup(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Product = cls.env["product.product"]
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B lookup"})
        cls.product = cls.Product.create(
            {
                "name": "Article lookup",
                "default_code": "LKP-REF-1",
                "barcode": "LKP-BC-1",
            }
        )
        cls.product_b = cls.Product.create(
            {
                "name": "Article lookup B",
                "default_code": "LKP-REF-B",
                "company_id": cls.company_b.id,
            }
        )

    def test_match_by_internal_reference(self):
        self.assertEqual(self.Product._wms_find_by_reference("LKP-REF-1"), self.product)

    def test_match_by_barcode(self):
        self.assertEqual(self.Product._wms_find_by_reference("LKP-BC-1"), self.product)

    def test_no_match(self):
        self.assertFalse(self.Product._wms_find_by_reference("LKP-UNKNOWN"))
        # Jamais par désignation.
        self.assertFalse(self.Product._wms_find_by_reference("Article lookup"))

    def test_company_filter(self):
        self.assertFalse(
            self.Product._wms_find_by_reference("LKP-REF-B", company=self.company_a)
        )
        self.assertEqual(
            self.Product._wms_find_by_reference("LKP-REF-B", company=self.company_b),
            self.product_b,
        )
        # Un article partagé (sans société) reste trouvé pour une société.
        self.assertEqual(
            self.Product._wms_find_by_reference("LKP-REF-1", company=self.company_a),
            self.product,
        )
        self.assertEqual(self.Product._wms_find_by_reference("LKP-REF-B"), self.product_b)


@tagged("post_install", "-at_install")
class TestProductLookupByClient(ReceptionListingCase):
    """CDC v3 §12.1 : la même référence peut désigner l'article de deux clients.

    L'import du listing cherche d'abord l'article du client du document, puis
    un article partagé (sans propriétaire), jamais celui d'un autre client.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Product = cls.env["product.product"]
        cls.company = cls.env.company
        cls.company.wms_3pl = True
        cls.client_a = cls.env["res.partner"].create({"name": "Client A lookup"})
        cls.client_b = cls.env["res.partner"].create({"name": "Client B lookup"})
        cls.client_c = cls.env["res.partner"].create({"name": "Client C lookup"})
        cls.shared = cls._product("Partagé lookup", "LKC-1")
        cls.owned_a = cls._product("Article A lookup", "LKC-1", cls.client_a)
        cls.owned_b = cls._product("Article B lookup", "LKC-1", cls.client_b)
        cls.only_b = cls._product("Seulement B lookup", "LKC-2", cls.client_b)

    @classmethod
    def _product(cls, name, code, owner=None):
        return cls.Product.create(
            {
                "name": name,
                "default_code": code,
                "company_id": cls.company.id,
                "wms_owner_id": owner.id if owner else False,
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )

    def _find(self, reference, owner):
        return self.Product._wms_find_by_reference(reference, self.company, owner)

    def test_document_client_article_first(self):
        self.assertEqual(self._find("LKC-1", self.client_a), self.owned_a)
        self.assertEqual(self._find("LKC-1", self.client_b), self.owned_b)

    def test_shared_article_when_the_client_has_none(self):
        self.assertEqual(self._find("LKC-1", self.client_c), self.shared)

    def test_client_article_with_a_padded_reference_first(self):
        """Une référence ancienne entourée d'espaces désigne le même article :
        celui du client passe avant l'article partagé ; la casse compte."""
        shared = self._product("Partagé padded lookup", "LKC-3")
        owned = self._product("Article A padded lookup", "LKC-3X", self.client_a)
        self.env.cr.execute(
            "UPDATE product_product SET default_code = ' LKC-3 ' WHERE id = %s", [owned.id]
        )
        owned.invalidate_recordset(["default_code"])
        self.assertEqual(self._find("LKC-3", self.client_a), owned)
        self.assertEqual(self._find("LKC-3", self.client_c), shared)
        self.assertFalse(self._find("lkc-3", self.client_a))

    def test_unicode_padded_reference_finds_only_itself(self):
        """Relecture, tour 18 : 'REF' et 'REF' suivi d'une espace insécable sont
        deux références d'un même client ; chacune ne trouve qu'elle-même. Des
        blancs ASCII autour désignent toujours la même référence."""
        plain = self._product("Article ASCII lookup", "LKN-1", self.client_a)
        nbsp = self._product("Article insécable lookup", "LKN-1 ", self.client_a)
        self.assertEqual(self._find("LKN-1", self.client_a), plain)
        self.assertEqual(self._find("LKN-1 ", self.client_a), nbsp)
        self.assertEqual(self._find(" LKN-1\t", self.client_a), plain)
        self.assertEqual(self._find(" LKN-1 \n", self.client_a), nbsp)
        self.assertFalse(self._find(" LKN-1", self.client_a))
        self.assertFalse(self._find("LKN-1 ", self.client_b))

    def test_like_wildcards_match_only_themselves(self):
        """Relecture, tour 17 : une référence importée `%` ou `_` ne charge
        pas le catalogue ; seuls les articles de cette référence exacte, sans
        ses espaces autour, sont candidats."""
        for index in range(5):
            self._product(f"Catalogue joker lookup {index}", f"LKJ-{index}", self.client_a)
        loaded = []
        Product = type(self.Product)
        search = Product.search

        def spy(records, domain, *args, **kwargs):
            found = search(records, domain, *args, **kwargs)
            loaded.append(len(found))
            return found

        with patch.object(Product, "search", spy):
            for reference in ("%", "_", "LKJ-_", "LKJ-%"):
                self.assertFalse(self._find(reference, self.client_a), reference)
        self.assertTrue(loaded)
        self.assertEqual(max(loaded), 0)
        joker = self._product("Joker lookup", "LKJ-X", self.client_a)
        self.env.cr.execute(
            "UPDATE product_product SET default_code = %s WHERE id = %s", [" % ", joker.id]
        )
        joker.invalidate_recordset(["default_code"])
        self.assertEqual(self._find("%", self.client_a), joker)
        self.assertFalse(self._find("_", self.client_a))

    def test_never_another_client_article(self):
        self.assertFalse(self._find("LKC-2", self.client_a))
        self.assertEqual(self._find("LKC-2", self.client_b), self.only_b)

    def test_never_a_variant_without_its_reference(self):
        """Décision du 17/11 : une variante générée sans référence ne sert à rien
        tant que sa fiche n'a pas reçu sa référence, même trouvée par son code-barres."""
        attribute = self.env["product.attribute"].create(
            {
                "name": "Calibre lookup",
                "value_ids": [Command.create({"name": "S"}), Command.create({"name": "L"})],
            }
        )
        variants = {}
        for owner in (self.client_a, None):
            template = self.env["product.template"].create(
                {
                    "name": "Article à variantes lookup %s" % (owner and owner.name),
                    "company_id": self.company.id,
                    "wms_owner_id": owner.id if owner else False,
                    "attribute_line_ids": [
                        Command.create(
                            {
                                "attribute_id": attribute.id,
                                "value_ids": [Command.set(attribute.value_ids.ids)],
                            }
                        )
                    ],
                }
            )
            variant = template.product_variant_ids[:1]
            variant.barcode = "LKC-BC-%s" % (owner.id if owner else "SHR")
            variants[owner] = variant
        for owner, variant in variants.items():
            with self.subTest(owner=owner):
                self.assertFalse(self._find(variant.barcode, owner or self.client_c))
                self.assertFalse(self.Product._wms_find_by_reference(variant.barcode))
        variant = variants[self.client_a]
        variant.default_code = "LKC-VAR-S"
        self.assertEqual(self._find(variant.barcode, self.client_a), variant)

    def test_never_a_single_generated_variant_without_its_reference(self):
        """Relecture, constat 1 : un article à une seule valeur d'attribut naît
        sans référence ; sa variante n'est pas trouvée, même par son code-barres."""
        attribute = self.env["product.attribute"].create(
            {"name": "Calibre unique lookup", "value_ids": [Command.create({"name": "U"})]}
        )
        template = self.env["product.template"].create(
            {
                "name": "Article à une valeur lookup",
                "company_id": self.company.id,
                "wms_owner_id": self.client_a.id,
                "attribute_line_ids": [
                    Command.create(
                        {
                            "attribute_id": attribute.id,
                            "value_ids": [Command.set(attribute.value_ids.ids)],
                        }
                    )
                ],
            }
        )
        variant = template.product_variant_ids
        self.assertEqual(len(variant), 1)
        self.assertFalse(variant.default_code)
        variant.barcode = "LKC-BC-ONE"
        self.assertFalse(self._find(variant.barcode, self.client_a))

    def test_never_a_shared_article_without_reference(self):
        """Relecture, tour 13 : dans un document 3PL, tout article sert par sa
        référence, même partagé et sans société ; trouvé par son code-barres
        ou non, il n'est pas rendu."""
        product = self.Product.create(
            {"name": "Partagé sans référence lookup", "barcode": "LKC-BC-SHARED"}
        )
        self.assertFalse(product.company_id or product.wms_owner_id or product.default_code)
        self.assertFalse(self._find("LKC-BC-SHARED", self.client_a))
        self.assertFalse(self.Product._wms_find_by_reference("LKC-BC-SHARED"))

    def test_confirm_refuses_a_shared_article_without_reference(self):
        shared = self.Product.create(
            {
                "name": "Partagé ancien lookup",
                "default_code": "LKC-SHL",
                "is_storable": True,
                "wms_zone_category_id": self.category.id,
            }
        )
        header = ["client_ref", "product_ref", "designation", "quantity", "pallet_ref"]
        rows = [header, ["CLI-LKC-SHL", "LKC-SHL", "Article", 5, "PAL-LKC-SHL"]]
        listing = self._import(make_xlsx(rows), "listing_lkc_shl.xlsx", owner=self.client_a)
        line = listing.line_ids
        self.assertEqual((line.product_id, line.state), (shared, "valid"))
        self.env.cr.execute(
            "UPDATE product_product SET default_code = NULL WHERE id = %s", [shared.id]
        )
        shared.invalidate_recordset(["default_code"])
        with self.assertRaisesRegex(UserError, "Partagé ancien lookup"):
            listing.action_confirm()
        self.assertFalse(listing.picking_id)

    def test_owner_change_refused_while_another_client_listing_is_open(self):
        """Une ligne valide d'un listing ouvert du client C ne sert pas un article
        devenu celui de B : le changement de client est refusé, pas l'inverse."""
        header = ["client_ref", "product_ref", "designation", "quantity", "pallet_ref"]
        rows = [header, ["CLI-LKC-OPEN", "LKC-1", "Article", 5, "PAL-LKC-OPEN"]]
        listing = self._import(make_xlsx(rows), "listing_lkc_open.xlsx", owner=self.client_c)
        line = listing.line_ids
        self.assertEqual((line.product_id, line.state), (self.shared, "valid"))
        template = self.shared.product_tmpl_id
        client_d = self.env["res.partner"].create({"name": "Client D lookup"})
        with self.assertRaisesRegex(UserError, listing.name):
            template.wms_owner_id = client_d
        template.wms_owner_id = self.client_c
        template.wms_owner_id = False
        listing.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).state = "cancelled"
        template.wms_owner_id = client_d
        self.assertEqual(template.wms_owner_id, client_d)

    def test_variant_move_refused_while_another_client_listing_is_open(self):
        """Déplacer la variante vers l'article d'un autre client vaut un changement
        de client : refusé tant que le listing ouvert du client C la sert."""
        header = ["client_ref", "product_ref", "designation", "quantity", "pallet_ref"]
        rows = [header, ["CLI-LKC-MOVE", "LKC-1", "Article", 5, "PAL-LKC-MOVE"]]
        listing = self._import(make_xlsx(rows), "listing_lkc_move.xlsx", owner=self.client_c)
        line = listing.line_ids
        self.assertEqual((line.product_id, line.state), (self.shared, "valid"))
        # Un client D sans article LKC-1 ; sa variante archivée laisse la place
        # à la variante déplacée.
        client_d = self.env["res.partner"].create({"name": "Client D move lookup"})
        target_variant = self._product("Cible D lookup", "LKC-4", client_d)
        target_variant.active = False
        target_d = target_variant.product_tmpl_id
        with self.assertRaisesRegex(UserError, listing.name):
            self.shared.product_tmpl_id = target_d
        listing.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).state = "cancelled"
        self.shared.product_tmpl_id = target_d
        self.assertEqual(self.shared.wms_owner_id, client_d)

    def test_never_an_article_with_a_blank_reference(self):
        """Une référence faite d'espaces (donnée existante) vaut une référence absente."""
        legacy = self.env["res.company"].create({"name": "Historique lookup"})
        product = self.Product.create(
            {
                "name": "Historique blanc lookup",
                "default_code": "  ",
                "barcode": "LKC-BC-BLANK",
                "company_id": legacy.id,
            }
        )
        self.assertEqual(
            self.Product._wms_find_by_reference("LKC-BC-BLANK", company=legacy), product
        )
        legacy.wms_3pl = True
        self.assertFalse(self.Product._wms_find_by_reference("LKC-BC-BLANK", company=legacy))

    def test_shared_variant_without_reference_outside_3pl_is_found(self):
        """Hors société 3PL et sans client, rien ne change (I5)."""
        other = self.env["res.company"].create({"name": "Hors 3PL lookup"})
        product = self.Product.create(
            {"name": "Hors 3PL lookup", "barcode": "LKC-BC-OTHER", "company_id": other.id}
        )
        self.assertEqual(
            self.Product._wms_find_by_reference("LKC-BC-OTHER", company=other), product
        )

    def test_listing_import_takes_the_listing_client_article(self):
        header = ["client_ref", "product_ref", "designation", "quantity", "pallet_ref"]
        rows = [
            header,
            ["CLI-LKC-1", "LKC-1", "Article", 5, "PAL-LKC-1"],
            ["CLI-LKC-2", "LKC-2", "Article", 5, "PAL-LKC-2"],
        ]
        listing = self._import(make_xlsx(rows), "listing_lkc.xlsx", owner=self.client_a)
        lines = listing.line_ids.sorted("sequence")
        self.assertEqual(lines[0].product_id, self.owned_a)
        # L'article de B n'est pas celui de A : la ligne est rejetée, jamais servie par B.
        self.assertNotEqual(lines[1].product_id, self.only_b)
        self.assertEqual(lines[1].state, "rejected")

    def test_confirm_refuses_a_valid_line_whose_article_has_no_reference(self):
        """Décision (b) du 17/11 : une variante sans référence ne sert pas. Une
        ligne qualifiée avant (donnée existante) ne confirme pas le listing."""
        legacy = self._product("Article ancien A lookup", "LKC-LEG", self.client_a)
        header = ["client_ref", "product_ref", "designation", "quantity", "pallet_ref"]
        rows = [header, ["CLI-LKC-LEG", "LKC-LEG", "Article", 5, "PAL-LKC-LEG"]]
        listing = self._import(make_xlsx(rows), "listing_lkc_leg.xlsx", owner=self.client_a)
        line = listing.line_ids
        self.assertEqual((line.product_id, line.state), (legacy, "valid"))
        self.env.cr.execute(
            "UPDATE product_product SET default_code = NULL WHERE id = %s", [legacy.id]
        )
        legacy.invalidate_recordset(["default_code"])
        with self.assertRaisesRegex(UserError, "Article ancien A lookup"):
            listing.action_confirm()
        self.assertEqual(listing.state, "analyzed")
        self.assertFalse(line.pallet_id)
        self.assertFalse(listing.picking_id)
