# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""CDC v3 §12.1 : deux clients peuvent employer la même référence d'article.

La demande de sortie sert l'article de son client, sinon un article partagé,
jamais l'article d'un autre client — à l'import comme à la saisie manuelle.
"""

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests.common import tagged

from ..models.wms_outbound_request_line import (
    REASON_MISSING,
    REASON_OWNER_MISMATCH,
    REASON_UNKNOWN_PRODUCT,
)
from .common import HEADER, OutboundRequestCase


@tagged("post_install", "-at_install")
class TestProductReferenceOwner(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.wms_3pl = True
        # Triés avant l'article d'Alpha : une recherche sans client prendrait celui de Gamma.
        cls.gamma_article = cls._make_owned_product("Article 1 Gamma 579", "PO-579", cls.gamma)
        cls.alpha_article = cls._make_owned_product("Article 2 Alpha 579", "PO-579", cls.alpha)
        cls.gamma_only = cls._make_owned_product("Article Gamma seul 579", "PG-579", cls.gamma)
        cls._make_pallet(cls.gamma_article, 30, owner=cls.gamma, name="G579")
        cls._make_pallet(cls.alpha_article, 30, owner=cls.alpha, name="A579")
        cls._make_pallet(cls.gamma_only, 30, owner=cls.gamma, name="GS579")
        cls.shared_579 = cls._make_product("Article partagé 579", "PS-579")
        cls._make_pallet(cls.shared_579, 30, owner=cls.alpha, name="S579")
        # Décision du 17/11 : une variante générée par Odoo naît sans référence
        # et ne sert à rien tant que sa fiche ne l'a pas reçue.
        attribute = cls.env["product.attribute"].create(
            {
                "name": "Calibre 579",
                "value_ids": [Command.create({"name": "S"}), Command.create({"name": "L"})],
            }
        )
        template_vals = {
            "name": "Article à variantes Alpha 579",
            "is_storable": True,
            "company_id": cls.company.id,
            "wms_owner_id": cls.alpha.id,
            "attribute_line_ids": [
                Command.create(
                    {
                        "attribute_id": attribute.id,
                        "value_ids": [Command.set(attribute.value_ids.ids)],
                    }
                )
            ],
        }
        if "wms_zone_category_id" in cls.env["product.template"]._fields:
            template_vals["wms_zone_category_id"] = cls.category.id
        template = cls.env["product.template"].create(template_vals)
        cls.unreferenced = template.product_variant_ids[:1]
        cls._make_pallet(cls.unreferenced, 30, owner=cls.alpha, name="V579")
        operator = cls.env.ref("wms_security.group_cariste")
        cls.requester, cls.approver = cls.env["res.users"].create(
            [
                {
                    "name": login,
                    "login": "%s@reference-owner.test" % login,
                    "group_ids": [Command.set([operator.id, cls.env.ref(group).id])],
                }
                for login, group in (
                    ("requester579", "wms_outbound_request.group_outbound_line_entry"),
                    (
                        "approver579",
                        "wms_outbound_request.group_outbound_urgent_change_approve",
                    ),
                )
            ]
        )

    @classmethod
    def _make_owned_product(cls, name, code, owner):
        product = cls._make_product(name, code)
        product.write({"company_id": cls.company.id, "wms_owner_id": owner.id})
        return product

    def _row(self, reference, quantity=5):
        return ["", reference, "Article", quantity, "carton", "", "", ""]

    def test_import_takes_the_request_client_article(self):
        request = self._import(self._make_request(), [list(HEADER), self._row("PO-579")])
        line = request.line_ids
        self.assertEqual(line.product_id, self.alpha_article)
        self.assertNotEqual(line.state, "rejected", line.rejection_reason)

    def test_import_ignores_the_client_article_of_another_company(self):
        """L'article du client dans une autre société ne cache pas l'article partagé."""
        other_company = self.env["res.company"].create(
            {"name": "Autre société 579", "wms_3pl": True}
        )
        elsewhere = self._make_product("Article Alpha autre société 579", "PC-579")
        elsewhere.write({"company_id": other_company.id, "wms_owner_id": self.alpha.id})
        shared = self._make_product("Article partagé société 579", "PC-579")
        shared.company_id = self.company
        self._make_pallet(shared, 30, owner=self.alpha, name="C579")
        request = self._import(self._make_request(), [list(HEADER), self._row("PC-579")])
        line = request.line_ids
        self.assertEqual(line.product_id, shared)
        self.assertNotEqual(line.state, "rejected", line.rejection_reason)

    def test_import_never_takes_another_client_article(self):
        request = self._import(self._make_request(), [list(HEADER), self._row("PG-579")])
        line = request.line_ids
        self.assertEqual(line.state, "rejected")
        self.assertFalse(line.product_id)
        self.assertTrue(line.rejection_reason.startswith(REASON_UNKNOWN_PRODUCT))

    def test_manual_line_refuses_another_client_article(self):
        request = self._make_request()
        wizard = self.env["wms.outbound.line.add"].create(
            {"request_id": request.id, "product_id": self.gamma_only.id, "quantity": 5}
        )
        wizard.action_add()
        line = request.line_ids
        self.assertEqual(line.state, "rejected")
        self.assertTrue(line.rejection_reason.startswith(REASON_OWNER_MISMATCH))

    # Modification urgente : une ligne ajoutée suit la règle de l'import.
    def _generated_request(self):
        request = self._import(self._make_request(), [list(HEADER), self._row("PO-579")])
        request.action_generate_picking()
        self.assertEqual(request.state, "done")
        return request

    def _propose_addition(self, request, product):
        return self.env["wms.outbound.change"].with_user(self.requester).create(
            {
                "request_id": request.id,
                "reason": "Le client ajoute un article",
                "line_ids": [Command.create({"product_id": product.id, "new_quantity": 3})],
            }
        )

    def test_urgent_change_cannot_add_another_client_article(self):
        request = self._generated_request()
        with self.assertRaisesRegex(UserError, "belongs to another client"):
            self._propose_addition(request, self.gamma_only)

    def test_urgent_change_approval_refuses_an_article_given_to_another_client(self):
        request = self._generated_request()
        change = self._propose_addition(request, self.shared_579)
        self.shared_579.product_tmpl_id.wms_owner_id = self.gamma
        with self.assertRaisesRegex(UserError, "belongs to another client"):
            change.with_user(self.approver).action_approve()
        self.assertFalse(
            request.line_ids.filtered(lambda line: line.product_id == self.shared_579)
        )

    def test_urgent_change_adds_a_shared_article(self):
        request = self._generated_request()
        change = self._propose_addition(request, self.shared_579)
        change.with_user(self.approver).action_approve()
        added = request.line_ids.filtered(lambda line: line.product_id == self.shared_579)
        self.assertEqual((added.state, added.quantity), ("accepted", 3))

    # Une ligne gardée par la modification suit la même règle qu'une ligne ajoutée.
    def _request_with_shared_line(self):
        request = self._import(
            self._make_request(),
            [list(HEADER), self._row("PO-579"), self._row("PS-579")],
        )
        request.action_generate_picking()
        self.assertEqual(request.state, "done")
        return request

    def _propose_quantity(self, request, product, quantity=2):
        line = request.line_ids.filtered(lambda line: line.product_id == product)
        return self.env["wms.outbound.change"].with_user(self.requester).create(
            {
                "request_id": request.id,
                "reason": "Le client réduit une ligne",
                "line_ids": [
                    Command.create({"request_line_id": line.id, "new_quantity": quantity})
                ],
            }
        )

    def test_urgent_change_cannot_keep_an_article_given_to_another_client(self):
        request = self._request_with_shared_line()
        self.shared_579.product_tmpl_id.wms_owner_id = self.gamma
        # La ligne modifiée comme la ligne gardée telle quelle.
        for product in (self.shared_579, self.alpha_article):
            with self.subTest(product=product.display_name):
                with self.assertRaisesRegex(UserError, "belongs to another client"):
                    self._propose_quantity(request, product)

    def test_urgent_change_approval_refuses_a_kept_article_given_to_another_client(self):
        request = self._request_with_shared_line()
        change = self._propose_quantity(request, self.alpha_article)
        self.shared_579.product_tmpl_id.wms_owner_id = self.gamma
        with self.assertRaisesRegex(UserError, "belongs to another client"):
            change.with_user(self.approver).action_approve()

    def test_urgent_change_cannot_keep_an_article_with_a_blank_reference(self):
        request = self._request_with_shared_line()
        self.env.cr.execute(
            "UPDATE product_product SET default_code = '   ' WHERE id = %s",
            [self.alpha_article.id],
        )
        self.alpha_article.invalidate_recordset(["default_code"])
        with self.assertRaisesRegex(UserError, "no internal reference"):
            self._propose_quantity(request, self.shared_579)

    # Une variante sans référence ne sert pas, choisie à la main non plus.
    def test_owner_change_refused_while_another_client_request_is_open(self):
        """Une ligne acceptée d'une demande d'Alpha encore à servir ne sert pas
        un article devenu celui de Gamma : le changement de client est refusé."""
        request = self._import(self._make_request(), [list(HEADER), self._row("PS-579")])
        line = request.line_ids
        self.assertEqual((line.product_id, line.state), (self.shared_579, "accepted"))
        template = self.shared_579.product_tmpl_id
        with self.assertRaisesRegex(UserError, request.name):
            template.wms_owner_id = self.gamma
        template.wms_owner_id = self.alpha
        template.wms_owner_id = False
        request.action_cancel()
        template.wms_owner_id = self.gamma
        self.assertEqual(template.wms_owner_id, self.gamma)

    def test_variant_move_refused_while_another_client_request_is_open(self):
        """Déplacer la variante vers l'article d'un autre client vaut un changement
        de client : refusé tant que la demande d'Alpha qui la sert est ouverte."""
        request = self._import(self._make_request(), [list(HEADER), self._row("PS-579")])
        self.assertEqual(request.line_ids.state, "accepted")
        # Les variantes cibles archivées laissent la place à la variante déplacée
        # (une seule variante active sans attribut par article).
        gamma_variant = self._make_owned_product("Article cible Gamma 579", "PT-579", self.gamma)
        shared_variant = self._make_product("Article cible partagé 579", "PU-579")
        (gamma_variant + shared_variant).active = False
        gamma_template = gamma_variant.product_tmpl_id
        shared_template = shared_variant.product_tmpl_id
        with self.assertRaisesRegex(UserError, request.name):
            self.shared_579.product_tmpl_id = gamma_template
        # Vers un article partagé : permis, comme rendre l'article partagé.
        self.shared_579.product_tmpl_id = shared_template
        request.action_cancel()
        self.shared_579.product_tmpl_id = gamma_template
        self.assertEqual(self.shared_579.wms_owner_id, self.gamma)

    def test_manual_line_refuses_a_variant_without_reference(self):
        request = self._make_request()
        wizard = self.env["wms.outbound.line.add"].create(
            {"request_id": request.id, "product_id": self.unreferenced.id, "quantity": 5}
        )
        wizard.action_add()
        line = request.line_ids
        self.assertEqual(line.state, "rejected")
        self.assertTrue(line.rejection_reason.startswith(REASON_MISSING), line.rejection_reason)
        self.assertIn("internal reference", line.rejection_reason)

    def _shared_unreferenced(self):
        """Relecture, tour 13 : un article partagé, sans société, sans référence."""
        product = self._make_product("Partagé sans référence 579", False)
        product.barcode = "BC-SHR-579"
        self.assertFalse(product.company_id or product.wms_owner_id or product.default_code)
        return product

    def test_manual_line_refuses_a_shared_article_without_reference(self):
        request = self._make_request()
        wizard = self.env["wms.outbound.line.add"].create(
            {"request_id": request.id, "product_id": self._shared_unreferenced().id, "quantity": 5}
        )
        wizard.action_add()
        line = request.line_ids
        self.assertEqual(line.state, "rejected")
        self.assertIn("internal reference", line.rejection_reason)

    def test_urgent_change_cannot_add_a_shared_article_without_reference(self):
        request = self._generated_request()
        with self.assertRaisesRegex(UserError, "no internal reference"):
            self._propose_addition(request, self._shared_unreferenced())

    def test_generate_refuses_a_shared_article_without_reference(self):
        request = self._import(self._make_request(), [list(HEADER), self._row("PS-579")])
        line = request.line_ids
        self.assertEqual((line.product_id, line.state), (self.shared_579, "accepted"))
        self.env.cr.execute(
            "UPDATE product_product SET default_code = NULL WHERE id = %s",
            [self.shared_579.id],
        )
        self.shared_579.invalidate_recordset(["default_code"])
        with self.assertRaisesRegex(UserError, "Article partagé 579"):
            request.action_generate_picking()
        self.assertFalse(request.picking_id)

    def test_urgent_change_cannot_add_a_variant_without_reference(self):
        request = self._generated_request()
        with self.assertRaisesRegex(UserError, "no internal reference"):
            self._propose_addition(request, self.unreferenced)

    def _blank_reference_article(self):
        """Un article d'une base existante dont la référence n'est faite que
        d'espaces : l'ORM la refuse, la donnée ancienne peut la porter."""
        product = self._make_owned_product("Article blanc Alpha 579", "PB-579", self.alpha)
        self._make_pallet(product, 30, owner=self.alpha, name="B579")
        self.env.cr.execute(
            "UPDATE product_product SET default_code = '   ' WHERE id = %s", [product.id]
        )
        product.invalidate_recordset(["default_code"])
        return product

    def test_manual_line_refuses_an_article_with_a_blank_reference(self):
        product = self._blank_reference_article()
        request = self._make_request()
        wizard = self.env["wms.outbound.line.add"].create(
            {"request_id": request.id, "product_id": product.id, "quantity": 5}
        )
        wizard.action_add()
        line = request.line_ids
        self.assertEqual(line.state, "rejected")
        self.assertTrue(line.rejection_reason.startswith(REASON_MISSING), line.rejection_reason)

    def test_urgent_change_cannot_add_an_article_with_a_blank_reference(self):
        product = self._blank_reference_article()
        request = self._generated_request()
        with self.assertRaisesRegex(UserError, "no internal reference"):
            self._propose_addition(request, product)

    def test_generate_refuses_an_accepted_line_whose_article_has_no_reference(self):
        """Décision (b) du 17/11 : une variante sans référence ne sert pas. Une
        ligne acceptée avant (donnée existante) ne génère pas le bon de sortie."""
        legacy = self._make_owned_product("Article ancien Alpha 579", "PL-579", self.alpha)
        self._make_pallet(legacy, 30, owner=self.alpha, name="L579")
        request = self._import(self._make_request(), [list(HEADER), self._row("PL-579")])
        line = request.line_ids
        self.assertEqual((line.product_id, line.state), (legacy, "accepted"))
        self.env.cr.execute(
            "UPDATE product_product SET default_code = NULL WHERE id = %s", [legacy.id]
        )
        legacy.invalidate_recordset(["default_code"])
        with self.assertRaisesRegex(UserError, "Article ancien Alpha 579"):
            request.action_generate_picking()
        self.assertFalse(request.picking_id)
        self.assertFalse(line.move_id)
