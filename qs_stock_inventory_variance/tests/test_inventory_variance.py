# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import InventoryVarianceCommon


@tagged("post_install", "-at_install")
class TestInventoryVariance(InventoryVarianceCommon):
    def test_recount_then_validation_by_another_user(self):
        """Three products, one at -12 % beyond the 5 % threshold: a recount, then the
        validation of a user who counted nothing; the counter cannot apply."""
        campaign = self._campaign()
        lines = self._lines(campaign)
        short, exact, close = lines
        for quant, quantity in zip(lines, (88, 100, 98), strict=True):
            self._count(quant, quantity, self.counter)
        self.assertRecordValues(
            lines,
            [
                {"qs_counter_id": self.counter.id, "qs_recount_required": True},
                {"qs_counter_id": self.counter.id, "qs_recount_required": False},
                {"qs_counter_id": self.counter.id, "qs_recount_required": False},
            ],
        )
        self.assertEqual(lines.mapped("qs_variance_percent"), [-12.0, 0.0, -2.0])
        (short | close).with_user(self.counter).write(
            {"qs_variance_reason_id": self.reason.id}
        )
        with self.assertRaisesRegex(UserError, "a recount must be entered"):
            self._apply(lines, self.validator)
        # The recount finds the same quantity, entered by another storekeeper.
        self._count(short, 88, self.recounter)
        self.assertRecordValues(
            short,
            [
                {
                    "qs_counter_id": self.counter.id,
                    "qs_first_count_qty": 88.0,
                    "qs_recount_user_id": self.recounter.id,
                }
            ],
        )
        self.assertEqual(short.qs_count_user_ids, self.counter | self.recounter)
        refused = [
            # Counted, though a member of the validation group.
            (self.counter, lines),
            # Even a line within the threshold: the campaign carries his line beyond.
            (self.counter, exact),
            # Recounted, and not a member.
            (self.recounter, lines),
            # Not a member.
            (self.storekeeper, close),
        ]
        for user, quants in refused:
            with (
                self.subTest(user=user.login, lines=len(quants)),
                self.assertRaisesRegex(AccessError, "Inventory variances / Validation"),
            ):
                self._apply(quants, user)
        self._apply(lines, self.validator)
        variances = campaign.qs_variance_line_ids.sorted(lambda v: v.product_id.id)
        common = {
            "product_categ_id": self.category.id,
            "location_id": self.shelf.id,
            "theoretical_qty": 100.0,
            "counter_id": self.counter.id,
            "applied_by_id": self.validator.id,
        }
        self.assertRecordValues(
            variances,
            [
                {
                    **common,
                    "product_id": short.product_id.id,
                    "counted_qty": 88.0,
                    "variance_qty": -12.0,
                    "variance_percent": -12.0,
                    "first_count_qty": 88.0,
                    "recount_user_id": self.recounter.id,
                    "recount_required": True,
                    "reason_id": self.reason.id,
                },
                {
                    **common,
                    "product_id": exact.product_id.id,
                    "counted_qty": 100.0,
                    "variance_qty": 0.0,
                    "variance_percent": 0.0,
                    "first_count_qty": 100.0,
                    "recount_user_id": False,
                    "recount_required": False,
                    "reason_id": False,
                },
                {
                    **common,
                    "product_id": close.product_id.id,
                    "counted_qty": 98.0,
                    "variance_qty": -2.0,
                    "variance_percent": -2.0,
                    "first_count_qty": 98.0,
                    "recount_user_id": False,
                    "recount_required": False,
                    "reason_id": self.reason.id,
                },
            ],
        )
        self.assertEqual(variances[0].move_id.quantity, 12.0)
        self.assertEqual(variances[0].move_id.location_dest_id.usage, "inventory")
        self.assertEqual(lines.mapped("quantity"), [88.0, 100.0, 98.0])
        # The count cycle of the applied lines is over.
        self.assertFalse(lines.filtered("qs_count_user_ids") | lines.filtered("qs_counter_id"))

    def test_average_cost_value(self):
        """At average cost, the variance value is the quantity times the average cost
        of the day: the value of the inventory move."""
        product = self.env["product.product"].create(
            {
                "name": "Average cost product",
                "type": "consu",
                "is_storable": True,
                "categ_id": self.category.id,
            }
        )
        self._receive(product, 100, 1000.0)
        self._receive(product, 100, 1200.0)
        self.assertAlmostEqual(product.standard_price, 11.0)
        campaign = self._campaign(product)
        line = self._lines(campaign)
        self._count(line, 176, self.counter)
        line.with_user(self.counter).qs_variance_reason_id = self.reason
        line.with_user(self.recounter).action_qs_confirm_recount()
        self._apply(line, self.validator)
        variance = campaign.qs_variance_line_ids
        self.assertRecordValues(
            variance,
            [
                {
                    "theoretical_qty": 200.0,
                    "counted_qty": 176.0,
                    "variance_qty": -24.0,
                    "variance_percent": -12.0,
                    "value": -264.0,
                }
            ],
        )
        self.assertAlmostEqual(variance.value, variance.variance_qty * product.standard_price)
        self.assertEqual(variance.move_id.value, variance.value)

    def test_reason_required_and_closed_campaign_kept(self):
        """A variance without reason is not applied; the closed campaign is read with
        its variances, printed, and its variances change no more."""
        campaign = self._campaign(self.products[0])
        line = self._lines(campaign)
        self._count(line, 99, self.counter)
        with self.assertRaisesRegex(UserError, "give it a variance reason"):
            self._apply(line, self.counter)
        line.with_user(self.counter).qs_variance_reason_id = self.reason
        # Within the threshold, and no line beyond it: the counter applies his count.
        self._apply(line, self.counter)
        campaign.with_user(self.counter).action_state_to_done()
        self.assertEqual(campaign.state, "done")
        variance = campaign.with_user(self.storekeeper).qs_variance_line_ids
        self.assertRecordValues(
            variance,
            [
                {
                    "variance_qty": -1.0,
                    "variance_percent": -1.0,
                    "counter_id": self.counter.id,
                    "applied_by_id": self.counter.id,
                    "reason_id": self.reason.id,
                    "recount_required": False,
                }
            ],
        )
        html = self.env["ir.actions.report"]._render_qweb_html(
            "qs_stock_inventory_variance.report_inventory_variance", campaign.ids
        )[0].decode()
        for text in (self.products[0].name, self.reason.name, "qs_counter"):
            self.assertIn(text, html)
        for operation in (lambda v: v.write({"variance_qty": 0}), lambda v: v.unlink()):
            with self.assertRaises(AccessError):
                operation(variance.with_user(self.manager))

    def test_counts_are_recorded_by_the_server(self):
        """Who counted comes from the user who writes the count, never from a value, a
        default or a context key; no path lets the counter apply his own variance."""
        campaign = self._campaign(self.products[0])
        line = self._lines(campaign)
        as_counter = line.with_user(self.counter).with_context(inventory_mode=True)
        with self.assertRaises(AccessError):
            as_counter.write({"inventory_quantity": 88, "qs_counter_id": self.validator.id})
        with self.assertRaises(AccessError):
            as_counter.write({"current_inventory_id": False})
        with self.assertRaises(AccessError):
            self.env["stock.quant"].with_user(self.counter).with_context(
                default_qs_recount_user_id=self.validator.id
            ).create(
                {"product_id": self.products[1].id, "location_id": self.shelf.id}
            )
        # The native assigned user names nobody: the writer of the count counted.
        as_counter.write({"inventory_quantity": 88, "user_id": self.validator.id})
        self.assertEqual(line.qs_counter_id, self.counter)
        # Clearing keeps the line beyond the threshold: the next count is a recount.
        as_counter.action_clear_inventory_quantity()
        self.assertRecordValues(
            line, [{"inventory_quantity_set": False, "qs_recount_required": True}]
        )
        self._count(line, 99, self.counter)
        self.assertRecordValues(
            line,
            [
                {
                    "qs_counter_id": self.counter.id,
                    "qs_first_count_qty": 88.0,
                    "qs_recount_user_id": self.counter.id,
                }
            ],
        )
        line.qs_variance_reason_id = self.reason
        wizard = (
            self.env["stock.inventory.adjustment.name"]
            .with_user(self.counter)
            .create({"quant_ids": [Command.set(line.ids)]})
        )
        with self.assertRaises(AccessError):
            wizard.action_apply()
        with self.assertRaises(AccessError):
            as_counter.write({"inventory_quantity_auto_apply": 97})
        # A count is not carried out of its campaign.
        for leave in ("action_state_to_done", "action_state_to_draft"):
            with self.assertRaisesRegex(UserError, "still has counted lines"):
                getattr(campaign.with_user(self.counter), leave)()
        # A validator who recounted the line cannot apply it; another one can.
        line.with_user(self.validator).action_qs_confirm_recount()
        with self.assertRaises(AccessError):
            self._apply(line, self.validator)
        self._apply(line, self.second_validator)
        self.assertEqual(
            campaign.qs_variance_line_ids.count_user_ids, self.counter | self.validator
        )

    def test_found_product_joins_the_campaign(self):
        """A quant created with its count inside the scope of a campaign in progress
        is a line of that campaign; a count left outside it is not applied."""
        campaign = self._campaign()
        bin_ = self.env["stock.location"].create(
            {"name": "Variance bin", "usage": "internal", "location_id": self.shelf.id}
        )
        Quant = self.env["stock.quant"].with_user(self.counter)
        found = Quant.with_context(inventory_mode=True).create(
            {"product_id": self.products[0].id, "location_id": bin_.id, "inventory_quantity": 4}
        )
        self.assertRecordValues(
            found,
            [
                {
                    "current_inventory_id": campaign.id,
                    "qs_counter_id": self.counter.id,
                    "qs_recount_required": True,
                }
            ],
        )
        self.assertIn(found, campaign.stock_quant_ids)
        with self.assertRaisesRegex(UserError, "give it a variance reason"):
            self._apply(found, self.counter)
        # Created with its count outside the inventory mode: linked the same way.
        direct = Quant.create(
            {"product_id": self.products[1].id, "location_id": bin_.id, "inventory_quantity": 2}
        )
        self.assertRecordValues(
            direct, [{"current_inventory_id": campaign.id, "qs_counter_id": self.counter.id}]
        )
        # A count that escaped the link is not applied outside its campaign.
        self.env["stock.quant"]._update_available_quantity(self.products[2], bin_, 3)
        loose = self.env["stock.quant"].search(
            [("product_id", "=", self.products[2].id), ("location_id", "=", bin_.id)]
        )
        self.assertFalse(loose.current_inventory_id)
        with self.assertRaisesRegex(UserError, "count it in that campaign"):
            loose.with_user(self.counter)._apply_inventory()
        # Outside the scope of every campaign, a count stays native.
        outside = self.env["stock.location"].create(
            {
                "name": "Out of campaign",
                "usage": "internal",
                "location_id": self.warehouse.view_location_id.id,
            }
        )
        native = Quant.with_context(inventory_mode=True).create(
            {"product_id": self.products[0].id, "location_id": outside.id, "inventory_quantity": 1}
        )
        self.assertFalse(native.current_inventory_id)
        self._apply(native, self.storekeeper)
        self.assertEqual(native.quantity, 1)

    def test_applied_variances_keep_their_counters_out(self):
        """After a partial application, whoever counted an applied line beyond the
        threshold still cannot apply the rest of the campaign."""
        campaign = self._campaign(self.products[:2])
        short, close = self._lines(campaign)
        self._count(short, 88, self.counter)
        self._count(close, 99, self.counter)
        (short | close).write({"qs_variance_reason_id": self.reason.id})
        short.with_user(self.recounter).action_qs_confirm_recount()
        self._apply(short, self.validator)
        self.assertFalse(short.current_inventory_id)
        for user in (self.counter, self.recounter, self.storekeeper):
            with (
                self.subTest(user=user.login),
                self.assertRaisesRegex(AccessError, "Inventory variances / Validation"),
            ):
                self._apply(close, user)
        self._apply(close, self.validator)
        self.assertEqual(len(campaign.qs_variance_line_ids), 2)

    def test_campaign_kept_while_counted_or_applied(self):
        """No way out of a campaign drops a pending count or its history: neither a
        direct write of the state nor a deletion."""
        campaign = self._campaign(self.products[:2])
        short, close = self._lines(campaign)
        self._count(short, 88, self.counter)
        for leave in (
            lambda c: c.write({"state": "draft"}),
            lambda c: c.write({"state": "cancel"}),
            lambda c: c.unlink(),
        ):
            with self.assertRaisesRegex(UserError, "still has counted lines"):
                leave(campaign.with_user(self.manager))
        self.assertEqual(short.current_inventory_id, campaign)
        # Once a line is applied, the campaign keeps its history.
        self._count(close, 99, self.counter)
        close.qs_variance_reason_id = self.reason
        short.with_user(self.counter).action_clear_inventory_quantity()
        self._apply(close, self.validator)
        as_manager = campaign.with_user(self.manager)
        as_manager.write({"state": "draft"})
        with self.assertRaisesRegex(UserError, "has applied variances"):
            as_manager.unlink()
        self.assertTrue(campaign.exists())

    def test_merged_duplicates_keep_their_counters(self):
        """Merging duplicate quants keeps every user who counted them; a merge that
        changes the counted quantity needs a new recount."""
        campaign = self._campaign(self.products[0])
        line = self._lines(campaign)
        self._count(line, 88, self.counter)
        line.with_user(self.recounter).action_qs_confirm_recount()
        line.qs_variance_reason_id = self.reason
        # An imported count line creates a duplicate of the same quant.
        duplicate = (
            self.env["stock.quant"]
            .with_user(self.validator)
            .with_context(inventory_mode=True, import_file=True)
            .create(
                {
                    "product_id": self.products[0].id,
                    "location_id": self.shelf.id,
                    "inventory_quantity": 2,
                }
            )
        )
        self.assertNotEqual(duplicate, line)
        self.env["stock.quant"]._merge_quants()
        self.assertFalse(duplicate.exists())
        self.assertRecordValues(
            line,
            [
                {
                    "inventory_quantity": 90.0,
                    "current_inventory_id": campaign.id,
                    "qs_recount_required": True,
                    "qs_recount_user_id": False,
                }
            ],
        )
        self.assertEqual(
            line.qs_count_user_ids, self.counter | self.recounter | self.validator
        )
        # The merged count no longer matches its stored variance: Odoo asks to
        # keep the counted quantity (conflict wizard), which then applies it.
        with self.assertRaisesRegex(UserError, "a recount must be entered"):
            self._keep_counted(line, self.second_validator)
        line.with_user(self.recounter).action_qs_confirm_recount()
        with self.assertRaisesRegex(AccessError, "Inventory variances / Validation"):
            self._keep_counted(line, self.validator)
        self._keep_counted(line, self.second_validator)
        self.assertEqual(line.quantity, 90.0)

    def test_merged_count_stays_pending_in_its_campaign(self):
        """A receipt creates an uncounted quant after the campaign started, an imported
        count duplicates it: the quant kept by the merge carries the count in the
        campaign, which cannot close over it."""
        campaign = self._campaign(self.products[0])
        bin_ = self.env["stock.location"].create(
            {"name": "Receipt bin", "usage": "internal", "location_id": self.shelf.id}
        )
        self._receive(self.products[0], 10, 100.0, location=bin_)
        received = self.env["stock.quant"].search(
            [("product_id", "=", self.products[0].id), ("location_id", "=", bin_.id)]
        )
        self.assertRecordValues(
            received, [{"inventory_quantity_set": False, "current_inventory_id": False}]
        )
        imported = (
            self.env["stock.quant"]
            .with_user(self.counter)
            .with_context(inventory_mode=True, import_file=True)
            .create(
                {
                    "product_id": self.products[0].id,
                    "location_id": bin_.id,
                    "inventory_quantity": 7,
                }
            )
        )
        self.assertEqual(imported.current_inventory_id, campaign)
        self.env["stock.quant"]._merge_quants()
        self.assertFalse(imported.exists())
        self.assertRecordValues(
            received,
            [
                {
                    "inventory_quantity": 7.0,
                    "inventory_quantity_set": True,
                    "current_inventory_id": campaign.id,
                    "qs_counter_id": self.counter.id,
                    "qs_first_count_qty": 7.0,
                    "qs_recount_required": True,
                }
            ],
        )
        self.assertIn(received, campaign.stock_quant_ids)
        with self.assertRaisesRegex(UserError, "still has counted lines"):
            campaign.with_user(self.manager).action_state_to_done()

    def _keep_counted(self, quant, user):
        """The conflict wizard's Keep Counted Quantity (an inventory administrator
        resolves it), then the application by ``user``."""
        action = self._apply(quant, user)
        self.assertEqual(action["res_model"], "stock.inventory.conflict")
        quant.inventory_diff_quantity = quant.inventory_quantity - quant.quantity
        # is_outdated does not depend on the variance: a new request reads it again.
        quant.invalidate_recordset(["is_outdated"])
        self.assertIsNone(self._apply(quant, user))

    def test_cleared_count_beyond_still_needs_a_validator(self):
        """Clearing a count beyond the threshold does not free the campaign: its
        counter still cannot apply another line without a validator."""
        campaign = self._campaign(self.products[:2])
        short, close = self._lines(campaign)
        self._count(short, 88, self.storekeeper)
        short.with_user(self.storekeeper).action_clear_inventory_quantity()
        self._count(close, 99, self.storekeeper)
        close.with_user(self.storekeeper).qs_variance_reason_id = self.reason
        with self.assertRaisesRegex(AccessError, "Inventory variances / Validation"):
            self._apply(close, self.storekeeper)
        self._apply(close, self.validator)
        self.assertEqual(close.quantity, 99.0)

    def test_empty_counted_line_survives_the_cleanup(self):
        """A line counted at 0, beyond the threshold, whose stock is then delivered:
        the cleanup of empty quants (opening Physical Inventory) keeps it, counters
        and mark included, and the campaign rule still sees it."""
        campaign = self._campaign(self.products[:2])
        empty, other = self._lines(campaign)
        self._count(empty, 0, self.counter)
        delivery = self.env["stock.move"].create(
            {
                "product_id": empty.product_id.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                "uom_id": empty.product_id.uom_id.id,
                "product_uom_qty": 100,
            }
        )
        delivery._action_confirm()
        delivery._action_assign()
        delivery.picked = True
        delivery._action_done()
        self.assertRecordValues(
            empty, [{"quantity": 0.0, "inventory_quantity": 0.0, "user_id": False}]
        )
        self.env["stock.quant"].with_user(self.storekeeper).action_view_inventory()
        self.assertTrue(empty.exists())
        self.assertRecordValues(
            empty,
            [
                {
                    "current_inventory_id": campaign.id,
                    "qs_counter_id": self.counter.id,
                    "qs_recount_required": True,
                }
            ],
        )
        self._count(other, 99, self.counter)
        other.qs_variance_reason_id = self.reason
        with self.assertRaisesRegex(AccessError, "Inventory variances / Validation"):
            self._apply(other, self.counter)

    def test_merged_zero_count_needs_a_new_recount(self):
        """A duplicate counted at 0 merged into a recounted line: the recount no longer
        covers the merged count, so a new one is required before applying."""
        product = self.products[2]
        self.env["stock.quant"]._update_available_quantity(product, self.shelf, -10)
        campaign = self._campaign(product)
        line = self._lines(campaign)
        self.assertEqual(line.quantity, 90.0)
        self._count(line, 80, self.counter)
        line.with_user(self.recounter).action_qs_confirm_recount()
        line.qs_variance_reason_id = self.reason
        duplicate = self.env["stock.quant"].create(
            {"product_id": product.id, "location_id": self.shelf.id, "quantity": 10}
        )
        self.assertNotEqual(duplicate, line)
        self._count(duplicate, 0, self.counter)
        duplicate.qs_variance_reason_id = self.reason
        self.assertEqual(duplicate.current_inventory_id, campaign)
        self.env["stock.quant"]._merge_quants()
        self.assertFalse(duplicate.exists())
        self.assertRecordValues(
            line,
            [
                {
                    "quantity": 100.0,
                    "inventory_quantity": 80.0,
                    "qs_recount_required": True,
                    "qs_recount_user_id": False,
                }
            ],
        )
        with self.assertRaisesRegex(UserError, "a recount must be entered"):
            line.with_user(self.validator)._apply_inventory()
        line.with_user(self.recounter).action_qs_confirm_recount()
        line.with_user(self.validator)._apply_inventory()
        self.assertEqual(line.quantity, 80.0)

    def test_variance_follows_the_on_hand_quantity(self):
        """A count of 100 against 100, then 20 delivered: the line is 25 % beyond the
        threshold now, whatever the variance Odoo stored at the count."""
        campaign = self._campaign(self.products[:2])
        counted, other = self._lines(campaign)
        self._count(counted, 100, self.storekeeper)
        self.assertFalse(counted.qs_recount_required)
        delivery = self.env["stock.move"].create(
            {
                "product_id": counted.product_id.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                "uom_id": counted.product_id.uom_id.id,
                "product_uom_qty": 20,
            }
        )
        delivery._action_confirm()
        delivery._action_assign()
        delivery.picked = True
        delivery._action_done()
        self.assertEqual(counted.quantity, 80.0)
        # The stored variance depends on the count only: it can keep the value of the
        # count time (0) after the move, as the review observed; set that state.
        counted.inventory_diff_quantity = 0.0
        self.assertEqual(counted.qs_variance_percent, 25.0)
        self.assertTrue(counted.qs_recount_waiting)
        self._count(other, 99, self.storekeeper)
        other.qs_variance_reason_id = self.reason
        with self.assertRaisesRegex(AccessError, "Inventory variances / Validation"):
            self._apply(other, self.storekeeper)
        with self.assertRaisesRegex(UserError, "give it a variance reason"):
            counted.with_user(self.storekeeper)._apply_inventory()
        counted.qs_variance_reason_id = self.reason
        with self.assertRaisesRegex(UserError, "a recount must be entered"):
            counted.with_user(self.validator)._apply_inventory()
        counted.with_user(self.recounter).action_qs_confirm_recount()
        with self.assertRaisesRegex(AccessError, "Inventory variances / Validation"):
            counted.with_user(self.storekeeper)._apply_inventory()
        counted.with_user(self.validator)._apply_inventory()
        self.assertEqual(counted.quantity, 100.0)
        variance = campaign.qs_variance_line_ids
        self.assertRecordValues(
            variance,
            [
                {
                    "theoretical_qty": 80.0,
                    "counted_qty": 100.0,
                    "variance_qty": 20.0,
                    "variance_percent": 25.0,
                    "recount_required": True,
                }
            ],
        )
        self.assertEqual(variance.move_id.quantity, 20.0)

    def test_marking_counted_is_a_count_entry(self):
        """Marking a line counted with the quantity it holds is a count entry too: a
        cleared count cannot come back unrecorded."""
        campaign = self._campaign(self.products[1])
        line = self._lines(campaign)
        self._count(line, 50, self.counter)
        # Clearing is not counting: the user who clears enters no count.
        line.with_user(self.validator).action_clear_inventory_quantity()
        self.assertRecordValues(
            line, [{"inventory_quantity_set": False, "qs_recount_required": True}]
        )
        self.assertEqual(line.qs_count_user_ids, self.counter)
        line.with_user(self.storekeeper).with_context(inventory_mode=True).write(
            {"inventory_quantity_set": True}
        )
        self.assertRecordValues(
            line,
            [
                {
                    "inventory_quantity_set": True,
                    "qs_counter_id": self.counter.id,
                    "qs_recount_user_id": self.storekeeper.id,
                }
            ],
        )
        self.assertEqual(line.qs_count_user_ids, self.counter | self.storekeeper)

    def test_uncounted_line_is_not_applied(self):
        """Applying a campaign line nobody counted is refused, with the counted
        line beside it: no quantity moves."""
        campaign = self._campaign(self.products[:2])
        counted, uncounted = self._lines(campaign)
        self._count(counted, 100, self.counter)
        self.assertFalse(uncounted.inventory_quantity_set)
        with self.assertRaisesRegex(UserError, "has no count entered"):
            self._apply(counted | uncounted, self.validator)
        self.assertEqual((counted | uncounted).mapped("quantity"), [100.0, 100.0])
        self.assertTrue(counted.inventory_quantity_set)
        self.assertEqual(campaign.state, "in_progress")
        self.assertFalse(campaign.sudo().qs_variance_line_ids)
        # A count with no counter (a line counted before the module recorded
        # counters, as an upgrade leaves it) is refused too.
        self._count(uncounted, 90, self.counter)
        uncounted.sudo().qs_counter_id = False
        self.assertTrue(uncounted.inventory_quantity_set)
        with self.assertRaisesRegex(UserError, "has no count entered"):
            self._apply(uncounted, self.validator)
        self.assertEqual(uncounted.quantity, 100.0)
        self.assertFalse(campaign.sudo().qs_variance_line_ids)

    def test_recount_confirmed_only_on_a_line_waiting_for_one(self):
        """Confirming a recount on a line within the threshold is refused and
        records no recount."""
        campaign = self._campaign(self.products[:1])
        line = self._lines(campaign)
        self._count(line, 98, self.counter)
        self.assertFalse(line.qs_recount_required)
        with self.assertRaisesRegex(UserError, "does not wait for a recount"):
            line.with_user(self.recounter).action_qs_confirm_recount()
        self.assertRecordValues(
            line, [{"qs_counter_id": self.counter.id, "qs_recount_user_id": False}]
        )

    def test_personal_defaults_never_count(self):
        """A user's personal defaults on the count fields and the campaign link fill
        no new quant, created by the user, under the user's sudo or by Odoo's
        inventory mode: the count is recorded from the user who enters it, and a
        validator who counted still cannot apply."""
        campaign = self._campaign(self.products[0])
        other = self.env["stock.inventory"].create(
            {
                "name": "Other campaign",
                "product_selection": "manual",
                "location_ids": [Command.set(self.shelf.ids)],
                "product_ids": [Command.set(self.products[1].ids)],
            }
        )
        bin_ = self.env["stock.location"].create(
            {"name": "Variance bin", "usage": "internal", "location_id": self.shelf.id}
        )
        defaults = {
            "qs_counter_id": self.validator.id,
            "qs_first_count_qty": 42.0,
            "qs_recount_user_id": self.validator.id,
            "qs_count_user_ids": [self.validator.id],
            "qs_recount_required": True,
            "current_inventory_id": other.id,
        }
        Default = self.env["ir.default"].with_user(self.counter)
        for name, value in defaults.items():
            Default.set("stock.quant", name, value, user_id=True)
        Quant = self.env["stock.quant"].with_user(self.counter)
        blank = {
            "qs_counter_id": False,
            "qs_first_count_qty": 0.0,
            "qs_recount_user_id": False,
            "qs_recount_required": False,
            "current_inventory_id": False,
        }
        keyed = Quant.sudo().with_context(default_qs_counter_id=self.validator.id)
        for label, model, product in (
            ("user", Quant, self.products[1]),
            ("sudo", Quant.sudo(), self.products[2]),
            ("sudo with a default_ key", keyed, self.products[1]),
        ):
            with self.subTest(path=label):
                quant = model.create({"product_id": product.id, "location_id": bin_.id})
                self.assertRecordValues(quant, [blank])
                self.assertFalse(quant.qs_count_user_ids)
        # An explicit default_ key of the user is still refused.
        with self.assertRaises(AccessError):
            Quant.with_context(default_qs_counter_id=self.validator.id).create(
                {"product_id": self.products[2].id, "location_id": bin_.id}
            )
        # Odoo's inventory mode creates the counted quant under the user's sudo: it
        # joins the campaign of its scope and records the user who counted.
        found = Quant.with_context(inventory_mode=True).create(
            {"product_id": self.products[0].id, "location_id": bin_.id, "inventory_quantity": 4}
        )
        self.assertRecordValues(
            found,
            [
                {
                    "current_inventory_id": campaign.id,
                    "qs_counter_id": self.counter.id,
                    "qs_first_count_qty": 4.0,
                    "qs_recount_user_id": False,
                    "qs_recount_required": True,
                }
            ],
        )
        self.assertEqual(found.qs_count_user_ids, self.counter)
        found.with_user(self.counter).write({"qs_variance_reason_id": self.reason.id})
        with self.assertRaisesRegex(UserError, "a recount must be entered"):
            self._apply(found, self.validator)
        self._count(found, 4, self.recounter)
        # The counter belongs to the validation group, but counted.
        with self.assertRaisesRegex(AccessError, "Inventory variances / Validation"):
            self._apply(found, self.counter)
        self._apply(found, self.validator)
        self.assertRecordValues(
            campaign.qs_variance_line_ids,
            [
                {
                    "counter_id": self.counter.id,
                    "recount_user_id": self.recounter.id,
                    "applied_by_id": self.validator.id,
                }
            ],
        )
        self.assertEqual(
            campaign.qs_variance_line_ids.count_user_ids, self.counter | self.recounter
        )
