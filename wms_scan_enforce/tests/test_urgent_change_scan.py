# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Après le premier scan, la modification urgente est refusée (9 octobre 2026).

L'écart entre la demande et le chargement se traite alors au contrôle au
chargement, par ses écarts motivés.
"""

from datetime import date

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase

from ..models.wms_loading_discrepancy import _INTERNAL_WRITE_KEY

LINE_ENTRY = "wms_outbound_request.group_outbound_line_entry"
APPROVE = "wms_outbound_request.group_outbound_urgent_change_approve"


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestUrgentChangeAfterScan(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.requester, cls.approver = (
            cls.env["res.users"].create(
                {
                    "name": login,
                    "login": "%s@urgent-scan.test" % login,
                    "group_ids": [
                        Command.set(
                            [
                                cls.env.ref("wms_security.group_cariste").id,
                                cls.env.ref(group).id,
                            ]
                        )
                    ],
                }
            )
            for login, group in (("requester", LINE_ENTRY), ("approver", APPROVE))
        )

    def setUp(self):
        super().setUp()
        self.request = self._make_request()
        self._import(
            self.request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        self.picking = self.request.action_generate_picking()
        self.picking.action_assign()
        self.assertTrue(self.picking.move_line_ids)

    def _propose(self):
        return (
            self.env["wms.outbound.change"]
            .with_user(self.requester)
            .create(
                {
                    "request_id": self.request.id,
                    "reason": "Le client a rappelé",
                    "new_requested_date": date(2026, 9, 8),
                }
            )
        )

    def test_a_scanned_pallet_refuses_the_change(self):
        self.picking.move_line_ids[:1].barcode_scanned = True
        with self.assertRaisesRegex(UserError, "loading control"):
            self.request.with_user(self.requester).action_urgent_change()
        with self.assertRaisesRegex(UserError, "loading control"):
            self._propose()

    def test_a_deleted_scanned_line_still_refuses_the_change(self):
        """Le premier scan reste acquis même si sa ligne disparaît."""
        line = self.picking.move_line_ids[:1]
        line.barcode_scanned = True
        line.unlink()
        with self.assertRaisesRegex(UserError, "loading control"):
            self._propose()
        self.assertTrue(self.picking.wms_first_scan_datetime)

    def test_the_first_scan_cannot_be_erased(self):
        self.picking.move_line_ids[:1].barcode_scanned = True
        self.picking.move_line_ids[:1].unlink()
        with self.assertRaises(AccessError):
            self.picking.write({"wms_first_scan_datetime": False})
        with self.assertRaises(AccessError):
            self.env["stock.picking"].create(
                {
                    "picking_type_id": self.picking.picking_type_id.id,
                    "wms_first_scan_datetime": False,
                }
            )
        with self.assertRaisesRegex(UserError, "loading control"):
            self._propose()

    def test_a_scan_under_tier_validation_still_works(self):
        """La trace du premier scan ne bloque pas un scan sous validation."""
        if "review_ids" not in self.picking._fields:
            self.skipTest("stock_picking_tier_validation is not installed")
        self.env["tier.definition"].create(
            {
                "name": "Urgent change scan test",
                "model_id": self.env.ref("stock.model_stock_picking").id,
                "review_type": "individual",
                "reviewer_id": self.approver.id,
                "definition_domain": "[('id', '=', %d)]" % self.picking.id,
            }
        )
        self.picking.request_validation()
        self.assertTrue(self.picking.review_ids)
        self.picking.move_line_ids[:1].barcode_scanned = True
        self.assertTrue(self.picking.wms_first_scan_datetime)

    def test_a_discrepancy_without_any_scan_allows_the_change(self):
        """Un écart constaté sans rien scanner ne ferme pas la modification."""
        self.env["wms.loading.discrepancy"].with_context(
            **{_INTERNAL_WRITE_KEY: True}
        ).create({"picking_id": self.picking.id, "dimension": "quantity"})
        self.assertTrue(self.picking.wms_loading_discrepancy_ids)
        self.assertEqual(self._propose().state, "requested")

    def test_a_confirmed_scan_point_refuses_the_change(self):
        self.picking.wms_scan_handler_datetime = fields.Datetime.now()
        with self.assertRaisesRegex(UserError, "loading control"):
            self._propose()

    def test_a_scan_before_approval_refuses_the_approval(self):
        change = self._propose()
        self.picking.move_line_ids[:1].barcode_scanned = True
        with self.assertRaisesRegex(UserError, "loading control"):
            change.with_user(self.approver).action_approve()
        self.assertEqual(change.state, "requested")
        self.assertEqual(self.request.picking_id, self.picking)
        self.assertNotEqual(self.picking.state, "cancel")

    def test_an_unscanned_delivery_still_changes(self):
        change = self._propose()
        change.with_user(self.approver).action_approve()
        self.assertEqual(change.state, "applied")
        self.assertEqual(self.picking.state, "cancel")
        self.assertEqual(self.request.requested_date, date(2026, 9, 8))
        self.assertNotEqual(self.request.picking_id, self.picking)
