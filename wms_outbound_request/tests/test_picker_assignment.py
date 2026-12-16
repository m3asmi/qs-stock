# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Assign the delivery operator without changing the request creator."""

from odoo.exceptions import ValidationError, UserError
from odoo.tests.common import new_test_user, tagged

from .common import HEADER, OutboundRequestCase


@tagged("at_install", "-post_install")
class TestPickerAssignment(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picker = new_test_user(
            cls.env, login="outbound_picker", groups="wms_security.group_cariste"
        )
        cls.non_stock_user = new_test_user(
            cls.env, login="outbound_stock_only", groups="stock.group_stock_user"
        )

    def _request_with_line(self):
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        return request

    def test_selected_operator_receives_delivery_and_my_transfers(self):
        request = self._request_with_line()
        creator = request.user_id
        request.picker_id = self.picker
        picking = request.action_generate_picking()
        self.assertEqual(request.user_id, creator)
        self.assertEqual(picking.user_id, self.picker)
        self.assertIn(
            picking,
            self.env["stock.picking"].search([("user_id", "=", self.picker.id)]),
        )

    def test_interactive_generation_requires_choice_without_changing_request(self):
        request = self._request_with_line()
        request.action_propose_pallets()
        state = request.state
        proposals = request.line_ids.proposed_pallet_ids
        with self.assertRaises(UserError):
            request.action_generate_picking_and_open()
        self.assertEqual(request.state, state)
        self.assertEqual(request.line_ids.proposed_pallet_ids, proposals)
        self.assertFalse(request.picking_id)
        self.assertFalse(request.line_ids.move_id)

    def test_stock_user_without_operator_role_is_rejected_before_delivery(self):
        request = self._request_with_line()
        with self.assertRaises(ValidationError):
            request.picker_id = self.non_stock_user
        self.assertFalse(request.picking_id)
        self.assertFalse(request.line_ids.move_id)

    def test_operator_without_delivery_company_is_rejected(self):
        other_company = self.env["res.company"].create(
            {"name": "Other picker company"}
        )
        other_picker = new_test_user(
            self.env,
            login="other_company_picker",
            groups="wms_security.group_cariste",
            company_id=other_company.id,
            company_ids=[(6, 0, other_company.ids)],
        )
        request = self._request_with_line()
        with self.assertRaises(ValidationError):
            request.picker_id = other_picker
        self.assertFalse(request.picking_id)
        self.assertFalse(request.line_ids.move_id)

    def test_archived_operator_is_rejected_even_with_active_test_disabled(self):
        request = self._request_with_line()
        self.picker.active = False
        with self.assertRaises(ValidationError):
            request.with_context(active_test=False).write({"picker_id": self.picker.id})
        self.assertFalse(request.picking_id)
        self.assertFalse(request.line_ids.move_id)

    def test_existing_internal_generation_still_works_without_choice(self):
        request = self._request_with_line()
        picking = request.action_generate_picking()
        self.assertEqual(picking.user_id, self.env.user)

    def test_non_3pl_request_is_not_stopped_by_missing_operator(self):
        other_company = self.env["res.company"].create({"name": "Non 3PL delivery"})
        self.assertFalse(other_company.wms_3pl)
        request = self.env["wms.outbound.request"].with_company(other_company).create(
            {"owner_id": self.alpha.id, "company_id": other_company.id}
        )
        with self.assertRaisesRegex(UserError, "no servable line"):
            request.action_generate_picking_and_open()
        stock_user = new_test_user(
            self.env,
            login="non_3pl_stock_user",
            groups="stock.group_stock_user",
            company_id=other_company.id,
            company_ids=[(6, 0, other_company.ids)],
        )
        request.picker_id = stock_user
        self.assertEqual(request.picker_id, stock_user)
