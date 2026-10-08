# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une demande de sortie sans fichier se saisit à la main (constat du 2026-09-23).

La liste des lignes est en lecture seule et le modèle refuse toute création
sans le jeton serveur : avant cet assistant, seule l'import créait des
lignes, et une commande passée par téléphone ne pouvait pas être servie. La
ligne saisie est qualifiée par la règle de l'import, jamais par une règle à
part.
"""

from lxml import etree

from unittest.mock import patch

from odoo.exceptions import AccessError, LockError
from odoo.tests import Form

from .common import OutboundRequestCase


class TestManualLines(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Depuis le 2026-10-08, le niveau ne suffit plus : l'assistant s'ouvre
        # par le groupe de saisie (test_line_entry_group.py).
        groups = (
            cls.env.ref("stock.group_stock_user")
            | cls.env.ref("wms_security.group_coordinateur_logistique")
            | cls.env.ref("wms_outbound_request.group_outbound_line_entry")
        )
        cls.coordinator = cls.env["res.users"].create(
            {
                "name": "Coordinateur lignes manuelles",
                "login": "coord_manual_lines",
                "group_ids": [(6, 0, groups.ids)],
            }
        )

    def _request(self):
        form = Form(self.env["wms.outbound.request"].with_user(self.coordinator))
        form.owner_id = self.alpha
        return form.save()

    def _add(self, request, product, quantity, lot=None, client_ref=""):
        wizard_form = Form(
            self.env["wms.outbound.line.add"]
            .with_user(self.coordinator)
            .with_context(default_request_id=request.id)
        )
        wizard_form.product_id = product
        if lot:
            wizard_form.lot_id = lot
        wizard_form.quantity = quantity
        wizard_form.client_ref = client_ref
        wizard_form.save().action_add()
        return request.line_ids.sorted("sequence")[-1]

    def test_button_is_on_the_draft_request(self):
        arch = etree.fromstring(
            self.env["wms.outbound.request"]
            .with_user(self.coordinator)
            .get_view(view_type="form")["arch"]
        )
        action = self.env.ref("wms_outbound_request.wms_outbound_line_add_action")
        buttons = arch.xpath("//header/button[@name='%d']" % action.id)
        self.assertEqual(len(buttons), 1)
        self.assertEqual(buttons[0].get("invisible"), "state != 'draft'")

    def test_coordinator_adds_a_line_then_proposes_and_generates(self):
        request = self._request()
        line = self._add(request, self.product_a, 30)
        self.assertEqual(line.state, "accepted")
        self.assertEqual(line.quantity, 30)
        request.action_propose_pallets()
        self.assertEqual(request.state, "proposed")
        self.assertTrue(line.proposed_pallet_ids)
        request.action_generate_picking()
        self.assertEqual(request.state, "done")
        self.assertEqual(request.picking_id.move_ids.product_uom_qty, 30)

    def test_line_without_stock_for_this_client_is_rejected(self):
        # Gamma possède le B ; Alpha n'en a aucun (INV-127).
        request = self._request()
        line = self._add(request, self.product_b, 5)
        self.assertEqual(line.state, "rejected")
        self.assertTrue(line.rejection_reason)

    def _lot_on_first_pallet(self, name="L1"):
        lot = self.env["stock.lot"].create(
            {"name": name, "product_id": self.product_a.id}
        )
        self.alpha_pallets_a[0].lot_line_ids.lot_id = lot.id
        return lot

    def test_earlier_lines_count_as_commitments(self):
        # Alpha a 200 cartons de A : 190 promis, il n'en reste que 10. La
        # seconde ligne porte un lot : sans lot, elle serait un doublon.
        lot = self._lot_on_first_pallet()
        request = self._request()
        self._add(request, self.product_a, 190, client_ref="CMD-1")
        second = self._add(request, self.product_a, 20, lot=lot, client_ref="CMD-2")
        self.assertEqual(second.state, "accepted")
        self.assertEqual(second.quantity, 10)
        self.assertTrue(second.is_partial)

    def test_same_line_twice_is_a_duplicate(self):
        request = self._request()
        self._add(request, self.product_a, 5)
        again = self._add(request, self.product_a, 5)
        self.assertEqual(again.state, "rejected")

    def test_coordinator_creates_a_request_from_the_form(self):
        """« Nouveau » puis « Enregistrer » : la garde refusait state='draft'."""
        request = self._request()
        self.assertEqual(request.state, "draft")
        self.assertEqual(request.owner_id, self.alpha)

    def test_chosen_article_is_never_replaced_by_a_namesake(self):
        """Deux articles peuvent partager une référence : le choisi reste servi."""
        namesake = self._make_product("Homonyme de A", self.product_a.default_code)
        request = self._request()
        line = self._add(request, namesake, 5)
        self.assertEqual(line.product_id, namesake)
        # Alpha n'a aucun stock de l'homonyme : refus, pas le stock de A.
        self.assertEqual(line.state, "rejected")

    def test_storekeeper_cannot_add_lines(self):
        """Sans le groupe de saisie, un magasinier n'ajoute pas de ligne."""
        storekeeper = self.env["res.users"].create(
            {
                "name": "Magasinier lignes manuelles",
                "login": "storekeeper_manual_lines",
                "group_ids": [(6, 0, self.env.ref("stock.group_stock_user").ids)],
            }
        )
        request = self._request()
        with self.assertRaises(AccessError):
            self.env["wms.outbound.line.add"].with_user(storekeeper).create(
                {"request_id": request.id, "product_id": self.product_a.id, "quantity": 1}
            )

    def test_half_carton_is_rejected_not_rounded(self):
        request = self._request()
        wizard = self.env["wms.outbound.line.add"].with_user(self.coordinator).create(
            {"request_id": request.id, "product_id": self.product_a.id, "quantity": 2.5}
        )
        wizard.action_add()
        self.assertEqual(request.line_ids.state, "rejected")

    # ------------------------------------------------------------------
    # Doublon : même article, même lot, quelle que soit la référence client
    # ------------------------------------------------------------------
    def test_same_article_and_lot_under_another_client_ref_is_a_duplicate(self):
        request = self._request()
        first = self._add(request, self.product_a, 5, client_ref="CMD-1")
        again = self._add(request, self.product_a, 5, client_ref="CMD-2")
        self.assertEqual(first.state, "accepted")
        self.assertEqual(again.state, "rejected")
        self.assertTrue(again.rejection_reason.startswith("duplicate:"))
        self.assertIn("change the quantity", again.rejection_reason)
        self.assertEqual(request.duplicate_count, 1)

    def test_same_article_other_lot_is_not_a_duplicate(self):
        lot = self._lot_on_first_pallet()
        request = self._request()
        self._add(request, self.product_a, 5)
        with_lot = self._add(request, self.product_a, 5, lot=lot)
        self.assertEqual(with_lot.state, "accepted")

    def test_manual_line_duplicating_an_imported_line_is_rejected(self):
        request = self._request()
        self._import(
            request,
            [["Client", "Référence article", "Quantité"], ["CMD-1", "PA-082", 5]],
        )
        self.assertEqual(request.accepted_count, 1)
        again = self._add(request, self.product_a, 5, client_ref="CMD-2")
        self.assertEqual(again.state, "rejected")

    # ------------------------------------------------------------------
    # Saisie simultanée : un message lisible, jamais « Cannot grab a lock »
    # ------------------------------------------------------------------
    def _locked(self):
        return patch.object(
            type(self.env["wms.outbound.request"]),
            "lock_for_update",
            side_effect=LockError("Cannot grab a lock on records"),
        )

    def _assert_readable_lock_error(self, call):
        with self._locked(), self.assertRaises(LockError) as caught:
            call()
        message = str(caught.exception)
        self.assertNotIn("Cannot grab", message)
        self.assertIn("another user", message)

    def test_concurrent_manual_add_says_what_to_do(self):
        request = self._request()
        wizard = self.env["wms.outbound.line.add"].with_user(self.coordinator).create(
            {"request_id": request.id, "product_id": self.product_a.id, "quantity": 1}
        )
        self._assert_readable_lock_error(wizard.action_add)
        self.assertFalse(request.line_ids, "rien n'est créé sous un verrou refusé")

    def test_concurrent_import_says_what_to_do(self):
        request = self._request()
        self._assert_readable_lock_error(
            lambda: self._import(
                request,
                [["Client", "Référence article", "Quantité"], ["CMD-1", "PA-082", 5]],
            )
        )

    def test_concurrent_picking_generation_says_what_to_do(self):
        request = self._request()
        self._add(request, self.product_a, 5)
        self._assert_readable_lock_error(request.action_generate_picking)
        self.assertFalse(request.picking_id)
