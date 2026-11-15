# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""An optional company policy requires transport details before dispatch."""

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from .test_carrier_note import _wms_category_vals


@tagged("post_install", "-at_install", "wms_reports")
class TestOutgoingTransportRequired(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The tier workflow is exercised by its own module tests. A report
        # module may be installed alone or beside it; keep this fixture on
        # transport validation, as test_carrier_note does.
        if "tier.definition" in cls.env:
            cls.env["tier.definition"].search(
                [("model_id.model", "=", "stock.picking")]
            ).unlink()
        cls.company = cls.env.company
        cls.other_company = cls.env["res.company"].create(
            {"name": "Other transport policy company"}
        )
        cls.customer_location = cls.env.ref("stock.stock_location_customers")
        cls.owner = cls.env["res.partner"].create({"name": "Transport customer"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Transport test carton",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )

    def _picking(self, code="outgoing", company=None):
        company = company or self.company
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        picking_type = {
            "incoming": warehouse.in_type_id,
            "internal": warehouse.int_type_id,
            "outgoing": warehouse.out_type_id,
        }[code]
        if code == "incoming":
            source = self.env.ref("stock.stock_location_suppliers")
            destination = warehouse.lot_stock_id
        elif code == "internal":
            source = warehouse.lot_stock_id
            destination = warehouse.wh_output_stock_loc_id or warehouse.lot_stock_id
        else:
            source = warehouse.lot_stock_id
            destination = self.customer_location
        return self.env["stock.picking"].create(
            {
                "company_id": company.id,
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "owner_id": self.owner.id if code == "outgoing" else False,
            }
        )

    def _ready_outgoing(self, company=None):
        company = company or self.company
        picking = self._picking(company=company)
        self.env["stock.quant"].create(
            {
                "product_id": self.product.id,
                "location_id": picking.location_id.id,
                "quantity": 5,
                "owner_id": self.owner.id,
                "company_id": company.id,
            }
        )
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product.id,
                "product_uom_qty": 5,
                "uom_id": self.product.uom_id.id,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
                "company_id": company.id,
            }
        )
        picking.action_confirm()
        picking.action_assign()
        picking.move_line_ids.quantity = 5
        if "barcode_scanned" in self.env["stock.move.line"]._fields:
            picking.move_line_ids.barcode_scanned = True
        return picking

    def test_company_option_is_off_by_default_and_shown_in_settings(self):
        self.assertFalse(self.company.wms_require_outgoing_transport)
        self.assertFalse(self.other_company.wms_require_outgoing_transport)
        settings = self.env["res.config.settings"].create({})
        settings.wms_require_outgoing_transport = True
        self.assertTrue(self.company.wms_require_outgoing_transport)
        self.assertFalse(self.other_company.wms_require_outgoing_transport)

    def test_button_validate_rejects_missing_or_blank_details(self):
        self.company.wms_require_outgoing_transport = True
        for values, missing in (
            ({}, "carrier"),
            ({"wms_carrier_name": "Carrier"}, "vehicle plate"),
            ({"wms_carrier_name": "   ", "wms_vehicle_plate": "1-AAA"}, "carrier"),
            (
                {"wms_carrier_name": "Carrier", "wms_vehicle_plate": " \t "},
                "vehicle plate",
            ),
        ):
            with self.subTest(values=values):
                picking = self._picking()
                picking.write(values)
                with self.assertRaisesRegex(UserError, "(?i)" + missing):
                    picking.button_validate()
                self.assertNotEqual(picking.state, "done")

    def test_direct_action_done_rejects_and_does_not_change_state(self):
        self.company.wms_require_outgoing_transport = True
        picking = self._picking()
        with self.assertRaisesRegex(UserError, "(?i)carrier.*vehicle plate"):
            picking._action_done()
        self.assertNotEqual(picking.state, "done")

    def test_direct_move_completion_rejects_missing_transport(self):
        self.company.wms_require_outgoing_transport = True
        picking = self._ready_outgoing()
        picking.move_ids.picked = True
        picking.move_line_ids.picked = True
        with self.assertRaisesRegex(UserError, "(?i)carrier.*vehicle plate"):
            picking.move_ids._action_done()
        self.assertNotEqual(picking.state, "done")
        self.assertNotEqual(picking.move_ids.state, "done")

    def test_direct_move_completion_rejects_qty_picked_before_quantity_copy(self):
        if "qty_picked" not in self.env["stock.move.line"]._fields:
            self.skipTest("stock_move_line_qty_picked is not installed")
        self.company.wms_require_outgoing_transport = True
        picking = self._ready_outgoing()
        line = picking.move_line_ids
        line.write({"quantity": 0, "qty_picked": 6})
        picking.move_ids.picked = True
        self.assertEqual(line.quantity, 0)
        self.assertTrue(line.picked)
        self.assertEqual(line.qty_picked, 6)
        with self.assertRaisesRegex(UserError, "(?i)carrier.*vehicle plate"):
            picking.move_ids._action_done()
        self.assertNotEqual(picking.state, "done")
        self.assertNotEqual(picking.move_ids.state, "done")

    def test_scrap_from_pending_outgoing_picking_needs_no_transport_details(self):
        self.company.wms_require_outgoing_transport = True
        picking = self._ready_outgoing()
        scrap = self.env["stock.move"].create(
            {
                "is_scrap": True,
                "picking_id": picking.id,
                "product_id": self.product.id,
                "quantity": 1,
                "restrict_partner_id": self.owner.id,
            }
        )
        scrap._action_scrap()
        self.assertEqual(scrap.state, "done")
        self.assertTrue(scrap.is_scrap)
        self.assertNotEqual(picking.state, "done")
        self.assertFalse(picking.wms_carrier_name)
        self.assertFalse(picking.wms_vehicle_plate)

    def test_picking_company_decides_policy_in_multi_record_validation(self):
        self.company.wms_require_outgoing_transport = True
        other_picking = self._picking(company=self.other_company)
        self.assertTrue(other_picking._wms_check_outgoing_transport())
        required_picking = self._picking(company=self.company)
        with self.assertRaises(UserError):
            (other_picking | required_picking)._wms_check_outgoing_transport()

    def test_transport_details_allow_dispatch_without_driver(self):
        self.company.wms_require_outgoing_transport = True
        picking = self._ready_outgoing()
        picking.write(
            {"wms_carrier_name": "Client pickup", "wms_vehicle_plate": "1-AAA"}
        )
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.wms_driver_name)

    def test_off_company_dispatches_without_transport_details(self):
        picking = self._ready_outgoing()
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, "done")

    def test_policy_does_not_cover_receipts_or_internal_transfers(self):
        self.company.wms_require_outgoing_transport = True
        self.assertTrue(self._picking(code="incoming")._wms_check_outgoing_transport())
        self.assertTrue(self._picking(code="internal")._wms_check_outgoing_transport())
