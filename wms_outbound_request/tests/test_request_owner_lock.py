# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le client d'une demande est celui contre lequel ses lignes ont été vérifiées.

INV-127 : une ligne ne porte que sur le stock du client de la demande. Le
client changé après l'import, le bon serait généré pour le nouveau client à
partir de lignes qualifiées contre l'ancien. Le client est donc gelé dès que la
demande porte des lignes ; les autres gardes de la demande (champs figés d'une
demande close, palette au quant d'un autre client, bon déjà lié) sont tenues
ici par un test chacune.
"""

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import tagged

from ..models.security import with_server_guard
from .common import HEADER, OutboundRequestCase


@tagged("at_install", "-post_install")
class TestRequestOwnerLock(OutboundRequestCase):
    def _rows(self, code, quantity):
        return [list(HEADER), ["REF-L", code, "Article", quantity, "carton", "", "", ""]]

    def _imported_request(self, code="PA-082", quantity=10):
        request = self._make_request(owner=self.alpha)
        self._import(request, self._rows(code, quantity))
        return request

    def test_owner_of_a_request_with_lines_cannot_change(self):
        request = self._imported_request()
        self.assertEqual(request.accepted_count, 1)
        with self.assertRaises(UserError):
            request.write({"owner_id": self.gamma.id})
        self.assertEqual(request.owner_id, self.alpha)
        # Le bon reste celui du client contre lequel les lignes ont été vérifiées.
        picking = request.action_generate_picking()
        self.assertEqual(picking.owner_id, self.alpha)

    def test_owner_of_a_request_with_only_rejected_lines_cannot_change(self):
        # Une ligne rejetée pour « indisponible » l'a été pour ce client.
        request = self._imported_request(code="PB-082")
        self.assertEqual(request.rejected_count, 1)
        with self.assertRaises(UserError):
            request.write({"owner_id": self.gamma.id})

    def test_owner_of_a_request_without_lines_can_change(self):
        request = self._make_request(owner=self.alpha)
        request.write({"owner_id": self.gamma.id})
        self.assertEqual(request.owner_id, self.gamma)

    def test_rewriting_the_same_owner_is_allowed(self):
        # Un formulaire peut renvoyer la valeur inchangée.
        request = self._imported_request()
        request.write({"owner_id": self.alpha.id, "partner_id": self.gamma.id})
        self.assertEqual(request.partner_id, self.gamma)

    def test_company_of_a_request_with_lines_cannot_change(self):
        # Les lignes ont été vérifiées contre le stock de la société de la demande.
        other = self.env["res.company"].create({"name": "Autre société"})
        self.env.user.company_ids |= other
        request = self._imported_request()
        self.assertEqual(request.accepted_count, 1)
        company = request.company_id
        with self.assertRaises(UserError):
            request.write({"company_id": other.id})
        self.assertEqual(request.company_id, company)
        # La société inchangée, renvoyée par un formulaire, reste permise.
        request.write({"company_id": company.id, "partner_id": self.gamma.id})
        self.assertEqual(request.partner_id, self.gamma)

    def test_company_of_a_request_without_lines_can_change(self):
        other = self.env["res.company"].create({"name": "Autre société"})
        self.env.user.company_ids |= other
        request = self._make_request(owner=self.alpha)
        request.write({"company_id": other.id})
        self.assertEqual(request.company_id, other)

    def test_request_cites_only_a_pallet_and_lot_of_its_company(self):
        """Une demande de A ne désigne ni une palette ni un lot de B, même
        écrite par le serveur."""
        other = self.env["res.company"].create({"name": "Autre société"})
        pallet_b = self.env["wms.pallet"].create(
            {
                "owner_id": self.alpha.id,
                "product_id": self.product_a.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": 10,
                "dimension_id": self.dimension.id,
                "company_id": other.id,
            }
        )
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self._make_request(owner=self.alpha, strategy="palette_precise", pallet=pallet_b)
        request = self._make_request(
            owner=self.alpha, strategy="palette_precise", pallet=self.alpha_pallets_a[0]
        )
        self.assertEqual(request.strategy_pallet_id, self.alpha_pallets_a[0])
        line = self._imported_request().line_ids[:1]
        lot_b = self.env["stock.lot"].create(
            {"name": "LOT-SOCIETE-B", "product_id": self.product_a.id, "company_id": other.id}
        )
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            with_server_guard(line).write({"lot_id": lot_b.id})
        self.assertFalse(line.lot_id)

    def test_frozen_fields_of_a_closed_request_are_refused(self):
        generated = self._imported_request()
        generated.action_generate_picking()
        self.assertEqual(generated.state, "done")
        with self.assertRaises(AccessError):
            generated.write({"requested_date": "2026-09-30"})
        cancelled = self._make_request(owner=self.alpha)
        cancelled.action_cancel()
        with self.assertRaises(AccessError):
            cancelled.write({"partner_id": self.gamma.id})

    def test_pallet_with_a_quant_of_another_client_is_not_served(self):
        """La palette est à Alpha, mais son quant consigné à Gamma : on ne sert pas."""
        pallet = self._make_pallet(self.product_shared, 30, owner=self.alpha, name="SQ")
        quants = self.env["stock.quant"].search([("package_id", "=", pallet.package_id.id)])
        quants.sudo().write({"owner_id": self.gamma.id})
        request = self._imported_request(code="PS-082")
        self.assertEqual(request.rejected_count, 1)
        self.assertTrue(request.line_ids.rejection_reason.startswith("unavailable:"))

        # Le même quant consigné à Alpha est servi.
        quants.sudo().write({"owner_id": self.alpha.id})
        served = self._imported_request(code="PS-082")
        self.assertEqual(served.accepted_count, 1)

    def test_request_already_linked_to_a_picking_never_generates_a_second(self):
        request = self._imported_request()
        picking = request.action_generate_picking()
        # Un état incohérent (lien au bon gardé hors de « done ») ne doit pas
        # produire un second bon : la garde du lien tient seule.
        with_server_guard(request).write({"state": "proposed"})
        self.assertEqual(request.picking_id, picking)
        with self.assertRaises(UserError):
            request.action_generate_picking()
        self.assertEqual(
            self.env["stock.picking"].search_count(
                [("wms_outbound_request_id", "=", request.id)]
            ),
            1,
        )
