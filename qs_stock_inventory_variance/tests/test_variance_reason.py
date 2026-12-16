# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from psycopg2 import IntegrityError

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import InventoryVarianceCommon


@tagged("post_install", "-at_install")
class TestVarianceReason(InventoryVarianceCommon):
    def test_free_entry_requires_a_reason(self):
        """A free entry without reason is refused, by the button and by any other
        validation; with a reason it is validated, and keeps it."""
        supplier = self.env.ref("stock.stock_location_suppliers")
        free_entry = self.env["stock.picking.type"].create(
            {
                "name": "Free entry",
                "sequence_code": "FREE",
                "code": "incoming",
                "company_id": self.company.id,
                "warehouse_id": self.warehouse.id,
                "default_location_src_id": supplier.id,
                "default_location_dest_id": self.shelf.id,
                "qs_variance_reason_required": True,
            }
        )
        product = self.products[0]
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": free_entry.id,
                "location_id": supplier.id,
                "location_dest_id": self.shelf.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_uom_qty": 5,
                            "uom_id": product.uom_id.id,
                            "location_id": supplier.id,
                            "location_dest_id": self.shelf.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.move_ids.quantity = 5
        picking.move_ids.picked = True
        as_storekeeper = picking.with_user(self.storekeeper)
        with self.assertRaisesRegex(UserError, "without a reason"):
            as_storekeeper.button_validate()
        with self.assertRaisesRegex(UserError, "without a reason"):
            as_storekeeper._action_done()
        as_storekeeper.qs_variance_reason_id = self.reason
        as_storekeeper.button_validate()
        self.assertEqual(picking.state, "done")
        with self.assertRaises(ValidationError):
            as_storekeeper.qs_variance_reason_id = False
        # A reason in use is archived, never deleted under the validated transfer.
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            self.reason.unlink()
        self.reason.action_archive()
        self.assertEqual(picking.qs_variance_reason_id, self.reason)

    def test_done_move_needs_the_reason(self):
        """A move created done, or a done line added, moves stock without the
        validation: on a transfer that requires a reason, it needs one too."""
        supplier = self.env.ref("stock.stock_location_suppliers")
        free_entry = self.env["stock.picking.type"].create(
            {
                "name": "Free entry",
                "sequence_code": "FREE",
                "code": "incoming",
                "company_id": self.company.id,
                "warehouse_id": self.warehouse.id,
                "default_location_src_id": supplier.id,
                "default_location_dest_id": self.shelf.id,
                "qs_variance_reason_required": True,
            }
        )
        product = self.products[0]
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": free_entry.id,
                "location_id": supplier.id,
                "location_dest_id": self.shelf.id,
            }
        )
        values = {
            "picking_id": picking.id,
            "product_id": product.id,
            "uom_id": product.uom_id.id,
            "product_uom_qty": 3,
            "location_id": supplier.id,
            "location_dest_id": self.shelf.id,
            "state": "done",
            "move_line_ids": [
                Command.create(
                    {
                        "product_id": product.id,
                        "uom_id": product.uom_id.id,
                        "quantity": 3,
                        "location_id": supplier.id,
                        "location_dest_id": self.shelf.id,
                    }
                )
            ],
        }
        Move = self.env["stock.move"].with_user(self.storekeeper)
        with self.assertRaisesRegex(UserError, "without a reason"):
            Move.create(values)
        picking.qs_variance_reason_id = self.reason
        move = Move.create(values)
        self.assertEqual(move.state, "done")
        self.assertEqual(product.with_context(location=self.shelf.id).qty_available, 103)

    def test_reason_kept_by_applied_variances(self):
        """A reason used by an applied variance cannot be deleted."""
        campaign = self._campaign(self.products[0])
        line = self._lines(campaign)
        self._count(line, 99, self.counter)
        line.qs_variance_reason_id = self.reason
        self._apply(line, self.counter)
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            self.reason.unlink()
        self.assertEqual(campaign.qs_variance_line_ids.reason_id, self.reason)

    def test_reason_justifying_a_shortage(self):
        """A reason justifies no shortage by default; inventory administrators mark it,
        storekeepers read the mark and cannot change it."""
        self.assertFalse(self.reason.justifies_shortage)
        destruction = (
            self.env["qs.stock.variance.reason"]
            .with_user(self.manager)
            .create({"name": "Destruction report", "justifies_shortage": True})
        )
        self.assertTrue(destruction.justifies_shortage)
        self.reason.with_user(self.manager).justifies_shortage = True
        self.assertTrue(self.reason.with_user(self.storekeeper).justifies_shortage)
        with self.assertRaises(AccessError):
            self.reason.with_user(self.storekeeper).justifies_shortage = False
        self.assertTrue(self.reason.justifies_shortage)

    def test_reasons_per_company(self):
        """Inventory administrators set the reasons of their company; storekeepers
        read them and see no other company's."""
        other = self.env["res.company"].create({"name": "Other variance company"})
        foreign = self.env["qs.stock.variance.reason"].create(
            {"name": "Theft", "company_id": other.id}
        )
        reasons = self.env["qs.stock.variance.reason"].with_user(self.storekeeper)
        self.assertEqual(reasons.search([("id", "in", (self.reason | foreign).ids)]), self.reason)
        with self.assertRaises(AccessError):
            reasons.create({"name": "Breakage"})
        breakage = (
            self.env["qs.stock.variance.reason"]
            .with_user(self.manager)
            .create({"name": "Breakage"})
        )
        self.assertEqual(breakage.company_id, self.company)
        with self.assertRaises(ValidationError):
            self.company.qs_inventory_recount_threshold = -1
