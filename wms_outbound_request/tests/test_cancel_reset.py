# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Annuler le bon de sortie d'une demande la remet en brouillon.

Décision de l'exploitant du 11 octobre 2026 : le bon annulé par l'annulation
native du transfert, la demande revient en brouillon sans bon, d'où elle se
régénère ou s'annule. Seul le bon de la demande compte : un reliquat annulé ne
la touche pas, et un bon qui a livré quelque chose ne la remet jamais en
brouillon.
"""

from odoo.tests import Form
from odoo.tests.common import tagged

from .common import HEADER, OutboundRequestCase


@tagged("at_install", "-post_install")
class TestCancelReset(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._make_pallet(cls.product_shared, 30, owner=cls.alpha, name="SA")

    def _generated_request(self, quantity=10):
        request = self._make_request(owner=self.alpha)
        rows = [
            list(HEADER),
            ["REF-S", "PS-082", "Article Partagé 082", quantity, "carton", "", "", ""],
        ]
        self._import(request, rows)
        picking = request.action_generate_picking()
        self.assertEqual(request.state, "done")
        return request, picking

    def _posted(self, request, text):
        return any(text in str(message.body or "") for message in request.message_ids)

    def test_cancelling_the_picking_puts_the_request_back_to_draft(self):
        request, picking = self._generated_request()
        picking.action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertEqual(request.state, "draft")
        self.assertFalse(request.picking_id)
        # Le bon annulé garde son lien : il reste la trace de la demande.
        self.assertEqual(picking.wms_outbound_request_id, request)
        self.assertTrue(self._posted(request, picking.name))

    def test_cancelling_every_move_resets_the_request(self):
        request, picking = self._generated_request()
        picking.move_ids._action_cancel()
        self.assertEqual(picking.state, "cancel")
        self.assertEqual(request.state, "draft")
        self.assertFalse(request.picking_id)

    def test_the_reset_request_generates_a_new_picking(self):
        request, picking = self._generated_request()
        picking.action_cancel()
        new_picking = request.action_generate_picking()
        self.assertNotEqual(new_picking, picking)
        self.assertEqual(request.state, "done")
        self.assertEqual(request.picking_id, new_picking)
        self.assertEqual(request.line_ids.move_id, new_picking.move_ids)

    def test_the_reset_request_can_be_cancelled(self):
        request, picking = self._generated_request()
        picking.action_cancel()
        request.action_cancel()
        self.assertEqual(request.state, "cancel")

    def test_cancelling_an_old_picking_again_leaves_the_new_one(self):
        request, picking = self._generated_request()
        picking.action_cancel()
        new_picking = request.action_generate_picking()
        picking.action_cancel()
        self.assertEqual(request.state, "done")
        self.assertEqual(request.picking_id, new_picking)

    def test_cancelling_a_backorder_leaves_the_request(self):
        # Hors société 3PL, le reliquat passe encore par l'assistant d'Odoo.
        self.env.company.wms_3pl = False
        request, picking = self._generated_request()
        picking.action_assign()
        picking.move_ids.picked = True
        picking.move_ids.quantity = 6
        res_dict = picking.button_validate()
        Form(
            self.env["stock.backorder.confirmation"].with_context(**res_dict["context"])
        ).save().process()
        backorder = self.env["stock.picking"].search([("backorder_id", "=", picking.id)])
        self.assertEqual(backorder.wms_outbound_request_id, request)
        backorder.action_cancel()
        self.assertEqual(backorder.state, "cancel")
        self.assertEqual(request.state, "done")
        self.assertEqual(request.picking_id, picking)
        self.assertFalse(self._posted(request, backorder.name))

    def test_a_picking_that_delivered_never_resets_the_request(self):
        request, picking = self._generated_request()
        picking.action_assign()
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        request._wms_reset_after_picking_cancel(picking)
        self.assertEqual(request.state, "done")
        self.assertEqual(request.picking_id, picking)
