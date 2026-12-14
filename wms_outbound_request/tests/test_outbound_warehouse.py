# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La demande de sortie porte l'entrepôt d'où elle part (audit, point 7).

Décision de Rachid du 26 octobre 2026 : avec deux entrepôts dans une société,
la sortie partait toujours du premier par séquence, et la proposition prenait
des palettes des deux. La demande nomme désormais son entrepôt ; une société à
un seul entrepôt n'a rien à choisir, et ses demandes antérieures sans entrepôt
continuent de fonctionner.
"""

from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import tagged

from ..models.security import with_server_guard
from .common import HEADER, OutboundRequestCase


@tagged("at_install", "-post_install")
class TestOutboundWarehouse(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.warehouse_1 = cls.stock.warehouse_id
        cls.warehouse_2 = cls.env["stock.warehouse"].create(
            {
                "name": "Entrepôt 2 TASK-340",
                "code": "W340",
                "company_id": cls.env.company.id,
            }
        )
        shelf_2 = cls.env["stock.location"].create(
            {
                "name": "Allée B1 340",
                "usage": "internal",
                "location_id": cls.warehouse_2.lot_stock_id.id,
            }
        )
        # La fabrique commune pose ses palettes sur ``cls.shelf`` : on la
        # pointe le temps d'une palette sur l'allée du second entrepôt. Sa DLC
        # est la plus courte, pour que FEFO la choisisse si rien ne l'écarte.
        shelf_1, cls.shelf = cls.shelf, shelf_2
        try:
            cls.pallet_wh2 = cls._make_pallet(
                cls.product_a,
                30,
                owner=cls.alpha,
                expiry_date=date(2026, 12, 1),
                name="W2",
            )
        finally:
            cls.shelf = shelf_1

    def _request_a(self, quantity, warehouse=None):
        request = self._make_request(owner=self.alpha)
        if warehouse is not None:
            request.warehouse_id = warehouse
        return self._request_a_rows(request, quantity)

    def _request_a_rows(self, request, quantity):
        rows = [list(HEADER)] + [
            ["REF-W", "PA-082", "Article A 082", quantity, "carton", "", "", ""]
        ]
        return self._import(request, rows)

    def test_two_warehouses_without_choice_are_refused(self):
        request = self._make_request(owner=self.alpha)
        self.assertFalse(request.warehouse_id)
        with self.assertRaisesRegex(UserError, "several warehouses"):
            request.action_propose_pallets()
        with self.assertRaisesRegex(UserError, "several warehouses"):
            request._wms_out_picking_type()
        self.assertEqual(request.state, "draft")

    def test_import_without_warehouse_is_refused(self):
        """Revue codex, point 1 : un import sans entrepôt comptait le stock de
        toute la société, et le choix de l'entrepôt ensuite ne le requalifiait
        jamais (40 gardés quand l'entrepôt 2 n'en a que 30)."""
        request = self._make_request(owner=self.alpha)
        with self.assertRaisesRegex(UserError, "several warehouses"):
            self._request_a_rows(request, 40)
        self.assertFalse(request.line_ids)

    def test_line_add_without_warehouse_is_refused(self):
        request = self._make_request(owner=self.alpha)
        wizard = self.env["wms.outbound.line.add"].create(
            {"request_id": request.id, "product_id": self.product_a.id, "quantity": 10}
        )
        with self.assertRaisesRegex(UserError, "several warehouses"):
            wizard.action_add()
        self.assertFalse(request.line_ids)

    def test_warehouse_of_a_request_with_lines_cannot_change(self):
        request = self._request_a(10, warehouse=self.warehouse_2)
        self.assertTrue(request.line_ids)
        with self.assertRaisesRegex(UserError, "warehouse of request"):
            request.warehouse_id = self.warehouse_1
        self.assertEqual(request.warehouse_id, self.warehouse_2)

    def test_warehouse_of_a_proposed_request_cannot_change(self):
        """Revue codex, point 2 : la proposition de l'ancien entrepôt restait."""
        # Une demande ne se propose qu'avec une ligne acceptée (relevé client du
        # 29 octobre 2026).
        request = self._request_a(10, warehouse=self.warehouse_2)
        request.action_propose_pallets()
        self.assertEqual(request.state, "proposed")
        with self.assertRaisesRegex(UserError, "warehouse of request"):
            request.warehouse_id = self.warehouse_1

    def test_draft_request_without_lines_can_change_warehouse(self):
        request = self._make_request(owner=self.alpha)
        request.warehouse_id = self.warehouse_2
        request.warehouse_id = self.warehouse_1
        self.assertEqual(request.warehouse_id, self.warehouse_1)

    def test_legacy_empty_warehouse_can_be_set_once(self):
        # Une demande proposée avant le champ, sans entrepôt.
        request = self._make_request(owner=self.alpha)
        with_server_guard(request).write({"state": "proposed"})
        request.warehouse_id = self.warehouse_2
        self.assertEqual(request.warehouse_id, self.warehouse_2)
        with self.assertRaisesRegex(UserError, "warehouse of request"):
            request.warehouse_id = self.warehouse_1

    def _legacy_request_a(self, quantity):
        """Une demande importée avant le champ : lignes qualifiées, sans entrepôt."""
        request = self._request_a(quantity, warehouse=self.warehouse_1)
        self.assertEqual(request.line_ids.quantity, quantity)
        self.env.cr.execute(
            "UPDATE wms_outbound_request SET warehouse_id = NULL WHERE id = %s",
            [request.id],
        )
        request.invalidate_recordset(["warehouse_id"])
        return request

    def test_legacy_lines_beyond_the_chosen_warehouse_are_refused(self):
        """Revue de la tâche 340, second tour : 40 cartons acceptés sur toute la
        société, l'entrepôt choisi n'en a que 30 ; la génération en sortait 40."""
        request = self._legacy_request_a(40)
        with self.assertRaisesRegex(UserError, r"(?s)PA-082.*40.*30"):
            request.warehouse_id = self.warehouse_2
        request.invalidate_recordset(["warehouse_id"])
        self.assertFalse(request.warehouse_id)
        self.assertEqual(request.line_ids.quantity, 40)

    def test_legacy_lines_within_the_chosen_warehouse_are_accepted(self):
        request = self._legacy_request_a(40)
        # L'entrepôt 1 porte 200 cartons d'Alpha.
        request.warehouse_id = self.warehouse_1
        self.assertEqual(request.warehouse_id, self.warehouse_1)
        self.assertEqual(request.line_ids.quantity, 40)

    def test_legacy_generated_request_leaves_from_its_picking_warehouse(self):
        """Une demande générée avant le champ, sans entrepôt : son bon dit d'où
        elle part, et la modification urgente compte ce stock-là."""
        request = self._request_a(10, warehouse=self.warehouse_2)
        request.action_generate_picking()
        self.env.cr.execute(
            "UPDATE wms_outbound_request SET warehouse_id = NULL WHERE id = %s",
            [request.id],
        )
        request.invalidate_recordset(["warehouse_id"])
        self.assertFalse(request.warehouse_id)
        self.assertEqual(request._wms_warehouse(), self.warehouse_2)
        # Les 30 cartons de l'entrepôt 2 ; sa propre réservation lui reste
        # acquise. Sans repli sur le bon, la société entière (230) ou un refus.
        self.assertEqual(request._wms_available_cartons(self.product_a), 30)

    def test_second_warehouse_proposes_and_ships_only_its_pallets(self):
        request = self._request_a(40, warehouse=self.warehouse_2)
        line = request.line_ids
        # Seuls les 30 cartons du second entrepôt comptent.
        self.assertEqual(line.quantity, 30)
        self.assertTrue(line.is_partial)
        request.action_propose_pallets()
        self.assertEqual(line.proposed_pallet_ids, self.pallet_wh2)
        picking = request.action_generate_picking()
        self.assertEqual(picking.picking_type_id, self.warehouse_2.out_type_id)
        self.assertEqual(picking.location_id.warehouse_id, self.warehouse_2)

    def test_first_warehouse_ignores_the_second_warehouse_pallets(self):
        request = self._request_a(10, warehouse=self.warehouse_1)
        request.action_propose_pallets()
        proposed = request.line_ids.proposed_pallet_ids
        self.assertTrue(proposed)
        self.assertNotIn(self.pallet_wh2, proposed)
        picking = request.action_generate_picking()
        self.assertEqual(picking.picking_type_id, self.warehouse_1.out_type_id)

    def test_single_warehouse_company_fills_it_and_keeps_legacy_requests(self):
        company = self.env["res.company"].create({"name": "Société 340 un entrepôt"})
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)]
        )
        self.assertEqual(len(warehouse), 1)
        request = (
            self.env["wms.outbound.request"]
            .with_context(allowed_company_ids=[company.id, self.env.company.id])
            .create({"owner_id": self.alpha.id, "company_id": company.id})
        )
        self.assertEqual(request.warehouse_id, warehouse)
        # Une demande antérieure à l'entrepôt : vide, elle part de l'unique.
        request.warehouse_id = False
        self.assertEqual(request._wms_out_picking_type(), warehouse.out_type_id)
        self.assertEqual(request._wms_required_warehouse(), warehouse)
        # La proposition ne bute plus sur l'entrepôt, seulement sur l'absence de
        # ligne acceptée (relevé client du 29 octobre 2026).
        with self.assertRaisesRegex(UserError, "no accepted line"):
            request.action_propose_pallets()
