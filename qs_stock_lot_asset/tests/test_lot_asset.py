# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from ast import literal_eval
from datetime import timedelta

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, new_test_user, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install")
class TestStockLotAsset(AccountTestInvoicingCommon):
    """The machine of serial number SN-1 is capitalised as asset A1. The serial number is
    sold when its last done move line ends at a customer location."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.company_data["company"]
        cls.other_data = cls.setup_other_company()
        cls.company_b = cls.other_data["company"]
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company_a.id)], limit=1
        )
        cls.stock_loc = cls.warehouse.lot_stock_id
        # A rental-out location: internal, the machine is still owned.
        cls.rental_loc = cls.env["stock.location"].create(
            {"name": "Rented Out", "location_id": cls.warehouse.view_location_id.id}
        )
        cls.transit_loc = cls.env["stock.location"].create(
            {"name": "Transit", "usage": "transit", "company_id": cls.company_a.id}
        )
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.machine = cls.env["product.product"].create(
            {"name": "Excavator", "is_storable": True, "tracking": "serial"}
        )
        cls.batch_product = cls.env["product.product"].create(
            {"name": "Spare Parts", "is_storable": True, "tracking": "lot"}
        )
        cls.Lot = cls.env["stock.lot"]
        cls.sn1 = cls.Lot.create(
            {"name": "SN-1", "product_id": cls.machine.id, "company_id": cls.company_a.id}
        )
        cls.sn2 = cls.Lot.create(
            {"name": "SN-2", "product_id": cls.machine.id, "company_id": cls.company_a.id}
        )
        cls.profile_a = cls._profile(cls.company_data)
        cls.profile_b = cls._profile(cls.other_data)
        cls.asset1 = cls._asset(cls.company_data, cls.profile_a, "Excavator SN-1", cls.sn1)
        cls.stock_user = new_test_user(
            cls.env,
            login="qs_sla_stock_user",
            groups="base.group_user,stock.group_stock_user",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )
        cls.accountant = new_test_user(
            cls.env,
            login="qs_sla_accountant",
            groups="base.group_user,account.group_account_manager",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )

    # helpers

    @classmethod
    def _env_of(cls, company):
        return cls.env(context=dict(cls.env.context, allowed_company_ids=company.ids))

    @classmethod
    def _profile(cls, data):
        env = cls._env_of(data["company"])
        return env["account.asset.profile"].create(
            {
                "name": "Machines",
                "company_id": data["company"].id,
                "account_expense_depreciation_id": data["default_account_expense"].id,
                "account_asset_id": data["default_account_assets"].id,
                "account_depreciation_id": data["default_account_assets"].id,
                "journal_id": data["default_journal_purchase"].id,
                "method_time": "year",
                "method_number": 5,
                "method_period": "year",
            }
        )

    @classmethod
    def _asset(cls, data, profile, name, lot=None):
        env = cls._env_of(data["company"])
        return env["account.asset"].create(
            {
                "name": name,
                "profile_id": profile.id,
                "purchase_value": 50000,
                "date_start": "2026-01-01",
                "qs_lot_id": lot.id if lot else False,
            }
        )

    def _move(self, lot, source, destination, env=None):
        """A done move of one unit of `lot` from `source` to `destination`."""
        env = env or self.env
        move = env["stock.move"].create(
            {
                "product_id": lot.product_id.id,
                "uom_id": lot.product_id.uom_id.id,
                "product_uom_qty": 1,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "company_id": env.company.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        move.move_line_ids.write({"lot_id": lot.id, "quantity": 1})
        move.picked = True
        move._action_done()
        self.assertEqual(move.state, "done")
        return move

    def _receive(self, lot, env=None):
        return self._move(lot, self.supplier_loc, self.stock_loc, env)

    def _sold(self, asset):
        # No invalidation by hand: the stock side drops the cached value.
        return asset.qs_lot_sold

    def _sold_filter_domain(self):
        """The domain of the filter Serial Number Sold of the asset search view."""
        arch = self.env["account.asset"].get_view(view_type="search")["arch"]
        node = etree.fromstring(arch).xpath("//filter[@name='qs_lot_sold']")
        self.assertEqual(len(node), 1)
        return literal_eval(node[0].get("domain"))

    # 1. the link

    def test_link_shows_on_both_sides(self):
        self.assertEqual(self.asset1.qs_lot_id, self.sn1)
        self.assertEqual(self.sn1.qs_asset_ids, self.asset1)
        self.assertFalse(self.sn2.qs_asset_ids)
        # A later capitalised overhaul of the same machine: several assets, one serial number.
        overhaul = self._asset(self.company_data, self.profile_a, "Overhaul SN-1", self.sn1)
        # The list of the lot follows, without invalidation by hand: create, relink, unlink.
        self.assertEqual(self.sn1.qs_asset_ids, self.asset1 | overhaul)
        overhaul.qs_lot_id = self.sn2
        self.assertEqual(self.sn1.qs_asset_ids, self.asset1)
        self.assertEqual(self.sn2.qs_asset_ids, overhaul)
        overhaul.unlink()
        self.assertFalse(self.sn2.qs_asset_ids)
        # A leased machine has no serial number of ours.
        leased = self._asset(self.company_data, self.profile_a, "Leased Crane")
        self.assertFalse(leased.qs_lot_id)
        self.assertFalse(self._sold(leased))
        # Not copied.
        self.assertFalse(self.asset1.copy().qs_lot_id)

    def test_lot_lists_its_archived_assets(self):
        self.assertEqual(self.sn1.qs_asset_ids, self.asset1)
        self.asset1.active = False
        self.assertEqual(self.sn1.qs_asset_ids, self.asset1)
        self.asset1.active = True
        self.asset1.qs_lot_id = self.sn2
        self.assertFalse(self.sn1.qs_asset_ids)
        self.assertEqual(self.sn2.qs_asset_ids, self.asset1)

    def test_only_serial_tracked_lots(self):
        batch = self.Lot.create({"name": "B-1", "product_id": self.batch_product.id})
        with self.assertRaisesRegex(ValidationError, "tracked by serial number"):
            self._asset(self.company_data, self.profile_a, "Spare Parts", batch)
        with self.assertRaisesRegex(ValidationError, "tracked by serial number"):
            self.asset1.qs_lot_id = batch
        self.assertEqual(self.asset1.qs_lot_id, self.sn1)
        # Whatever wrote the lot: a form, an accountant without stock rights.
        with self.assertRaisesRegex(ValidationError, "tracked by serial number"):
            self.asset1.with_user(self.accountant).write({"qs_lot_id": batch.id})

    def test_company_of_the_lot(self):
        lot_b = self.Lot.create(
            {"name": "SN-B", "product_id": self.machine.id, "company_id": self.company_b.id}
        )
        with self.assertRaises(UserError):
            self.asset1.qs_lot_id = lot_b
        # A lot shared by all companies is accepted.
        shared = self.Lot.create({"name": "SN-S", "product_id": self.machine.id})
        self.asset1.qs_lot_id = shared
        self.assertEqual(self.asset1.qs_lot_id, shared)

    def test_linked_lot_keeps_its_product_and_company(self):
        # Edited from the lot, by a stock user who reads no asset.
        lot = self.sn1.with_user(self.stock_user)
        with self.assertRaisesRegex(ValidationError, "tracked by serial number"):
            lot.product_id = self.batch_product
        self.assertEqual(self.sn1.product_id, self.machine)
        with self.assertRaises(UserError):
            self.sn1.company_id = self.company_b
        self.assertEqual(self.sn1.company_id, self.company_a)
        # Shared by all companies: still accepted.
        lot.company_id = False
        self.assertFalse(self.sn1.company_id)
        # An archived asset still holds its serial number.
        self.asset1.active = False
        with self.assertRaisesRegex(ValidationError, "tracked by serial number"):
            self.sn1.product_id = self.batch_product
        # An unlinked lot is free.
        self.sn2.product_id = self.batch_product
        self.assertEqual(self.sn2.product_id, self.batch_product)

    def test_product_of_a_linked_lot_stays_serial_tracked(self):
        with self.assertRaisesRegex(ValidationError, "tracked by serial number"):
            self.machine.product_tmpl_id.tracking = "lot"
        self.assertEqual(self.machine.tracking, "serial")
        with self.assertRaisesRegex(ValidationError, "tracked by serial number"):
            self.machine.tracking = False
        # A product with no linked serial number changes freely.
        self.batch_product.tracking = "serial"
        self.assertEqual(self.batch_product.tracking, "serial")

    # 3. sold or not

    def test_not_sold_without_moves(self):
        self.assertFalse(self._sold(self.asset1))

    def test_sold_after_delivery_to_customer(self):
        self._receive(self.sn1)
        self.assertFalse(self._sold(self.asset1))
        self._move(self.sn1, self.stock_loc, self.customer_loc)
        self.assertTrue(self._sold(self.asset1))

    def test_not_sold_at_internal_or_transit_location(self):
        self._receive(self.sn1)
        self._move(self.sn1, self.stock_loc, self.rental_loc)
        self.assertFalse(self._sold(self.asset1))
        self._move(self.sn1, self.rental_loc, self.transit_loc)
        self.assertFalse(self._sold(self.asset1))

    def test_not_sold_after_return_from_customer(self):
        self._receive(self.sn1)
        self._move(self.sn1, self.stock_loc, self.customer_loc)
        self.assertTrue(self._sold(self.asset1))
        self._move(self.sn1, self.customer_loc, self.stock_loc)
        self.assertFalse(self._sold(self.asset1))

    def test_last_line_by_date_then_id(self):
        self._receive(self.sn1)
        delivery = self._move(self.sn1, self.stock_loc, self.customer_loc)
        # A line done later in the database but dated before the delivery does not count
        # as the last one.
        back = self._move(self.sn1, self.customer_loc, self.stock_loc)
        back.move_line_ids.date = delivery.move_line_ids.date - timedelta(days=1)
        self.assertTrue(self._sold(self.asset1))
        # Same date: the highest id is the last one.
        back.move_line_ids.date = delivery.move_line_ids.date
        self.assertFalse(self._sold(self.asset1))

    def test_sold_follows_the_moves_in_one_transaction(self):
        asset2 = self._asset(self.company_data, self.profile_a, "Excavator SN-2", self.sn2)
        domain = self._sold_filter_domain()
        Asset = self.env["account.asset"]

        def assert_sold(expected):
            # The compute, read with no invalidation by hand, and the filter agree.
            for asset in self.asset1 | asset2:
                self.assertEqual(asset.qs_lot_sold, asset in expected, asset.name)
            found = Asset.search(domain + [("id", "in", (self.asset1 | asset2).ids)])
            self.assertEqual(found, expected)

        self._receive(self.sn1)
        assert_sold(Asset)
        delivery = self._move(self.sn1, self.stock_loc, self.customer_loc)
        assert_sold(self.asset1)
        self._move(self.sn1, self.customer_loc, self.stock_loc)
        assert_sold(Asset)
        # A done line written: its date, then its lot.
        delivery.move_line_ids.date = fields.Datetime.now() + timedelta(days=1)
        assert_sold(self.asset1)
        delivery.move_line_ids.lot_id = self.sn2
        assert_sold(asset2)

    def _assert_sold_agrees(self, asset, expected):
        """The compute, read with no invalidation by hand, and the filter agree."""
        self.assertEqual(asset.qs_lot_sold, expected)
        found = self.env["account.asset"].search(
            self._sold_filter_domain() + [("id", "=", asset.id)]
        )
        self.assertEqual(bool(found), expected)

    def test_done_move_redated(self):
        self._receive(self.sn1)
        delivery = self._move(self.sn1, self.stock_loc, self.customer_loc)
        back = self._move(self.sn1, self.customer_loc, self.stock_loc)
        self._assert_sold_agrees(self.asset1, False)
        # The return re-dated before the delivery, on the move: the delivery is the last.
        back.write({"date": delivery.date - timedelta(days=1)})
        self.assertEqual(back.move_line_ids.date, delivery.date - timedelta(days=1))
        self._assert_sold_agrees(self.asset1, True)
        back.write({"date": delivery.date + timedelta(days=1)})
        self._assert_sold_agrees(self.asset1, False)

    def test_line_corrected_to_zero_does_not_count(self):
        self._receive(self.sn1)
        self._move(self.sn1, self.stock_loc, self.rental_loc)
        delivery = self._move(self.sn1, self.rental_loc, self.customer_loc)
        self._assert_sold_agrees(self.asset1, True)
        # The delivery corrected to nothing: the machine is at the rental-out location.
        delivery.move_line_ids.quantity = 0
        self._assert_sold_agrees(self.asset1, False)
        delivery.move_line_ids.quantity = 1
        self._assert_sold_agrees(self.asset1, True)

    # 4. the accountant's filter

    def test_filter_equals_the_compute(self):
        domain = self._sold_filter_domain()
        self.assertIn(("qs_lot_sold", "=", True), domain)
        asset2 = self._asset(self.company_data, self.profile_a, "Excavator SN-2", self.sn2)
        leased = self._asset(self.company_data, self.profile_a, "Leased Crane")
        removed = self._asset(self.company_data, self.profile_a, "Removed SN-1", self.sn1)
        removed.state = "removed"
        for lot in self.sn1 | self.sn2:
            self._receive(lot)
        self._move(self.sn1, self.stock_loc, self.customer_loc)
        self._move(self.sn2, self.stock_loc, self.rental_loc)
        assets = self.asset1 | asset2 | leased | removed
        Asset = self.env["account.asset"]
        found = Asset.search(domain + [("id", "in", assets.ids)])
        self.assertEqual(found, self.asset1)
        self.assertEqual(
            found,
            assets.filtered(lambda a: self._sold(a) and a.state != "removed"),
        )
        sold = Asset.search([("qs_lot_sold", "=", True), ("id", "in", assets.ids)])
        self.assertEqual(sold, self.asset1 | removed)
        not_sold = Asset.search([("qs_lot_sold", "=", False), ("id", "in", assets.ids)])
        self.assertEqual(not_sold, asset2 | leased)
        self.assertEqual(not_sold, assets.filtered(lambda a: not self._sold(a)))

    def test_filter_follows_the_companies_of_the_user(self):
        lot_b = self.Lot.create(
            {"name": "SN-B", "product_id": self.machine.id, "company_id": self.company_b.id}
        )
        asset_b = self._asset(self.other_data, self.profile_b, "Excavator SN-B", lot_b)
        self._move(lot_b, self.supplier_loc, self.customer_loc, self._env_of(self.company_b))
        self._receive(self.sn1)
        self._move(self.sn1, self.stock_loc, self.customer_loc)
        self.assertTrue(self._sold(asset_b))
        found = self.env["account.asset"].with_user(self.accountant).search(
            self._sold_filter_domain()
        )
        self.assertEqual(found, self.asset1)

    # rights

    def test_accountant_without_stock_rights(self):
        self.assertFalse(self.accountant.has_group("stock.group_stock_user"))
        self._receive(self.sn1)
        self._move(self.sn1, self.stock_loc, self.customer_loc)
        asset = self.asset1.with_user(self.accountant)
        self.assertTrue(asset.qs_lot_sold)
        values = asset.web_read(
            {"qs_lot_id": {"fields": {"display_name": {}}}, "qs_lot_sold": {}}
        )
        self.assertEqual(values[0]["qs_lot_id"]["display_name"], "SN-1")
        self.assertTrue(values[0]["qs_lot_sold"])
        self.assertEqual(
            asset.search(self._sold_filter_domain() + [("id", "=", asset.id)]), asset
        )
        with Form(asset) as form:
            self.assertEqual(form.qs_lot_id, self.sn1)
            form.name = "Excavator SN-1 (sold)"
        self.assertEqual(asset.name, "Excavator SN-1 (sold)")
        # He links a serial number by the ORM too (the checks run whatever his rights).
        asset.write({"qs_lot_id": self.sn2.id})
        self.assertEqual(self.asset1.qs_lot_id, self.sn2)
        self.assertFalse(asset.qs_lot_sold)

    def test_accountant_picks_a_serial_number(self):
        lot_b = self.Lot.create(
            {"name": "SN-B", "product_id": self.machine.id, "company_id": self.company_b.id}
        )
        self.Lot.create({"name": "SN-BATCH", "product_id": self.batch_product.id})
        asset = self.asset1.with_user(self.accountant)
        # The dropdown of the field: its domain, the user's rights and companies.
        domain = literal_eval(asset._fields["qs_lot_id"].domain)
        found = self.env["stock.lot"].with_user(self.accountant).name_search("SN", domain)
        self.assertEqual({lot_id for lot_id, _name in found}, set((self.sn1 | self.sn2).ids))
        self.assertNotIn(lot_b.id, [lot_id for lot_id, _name in found])
        with Form(asset) as form:
            form.qs_lot_id = self.sn2
        self.assertEqual(self.asset1.qs_lot_id, self.sn2)
        # Read only: he changes no lot.
        with self.assertRaises(AccessError):
            self.sn2.with_user(self.accountant).ref = "Changed"
        with self.assertRaises(AccessError):
            self.env["stock.lot"].with_user(self.accountant).create(
                {"name": "SN-9", "product_id": self.machine.id}
            )

    def test_stock_user_without_accounting_rights(self):
        self.assertFalse(self.stock_user.has_group("account.group_account_invoice"))
        self.assertFalse(self.stock_user.has_group("account.group_account_readonly"))
        Lot = self.env["stock.lot"].with_user(self.stock_user)
        # Opens a lot with an asset: the assets are not in his form.
        with Form(self.sn1.with_user(self.stock_user)) as form:
            self.assertNotIn("qs_asset_ids", form._view["fields"])
            form.ref = "Yard 3"
        self.assertEqual(self.sn1.ref, "Yard 3")
        self.assertNotIn("qs_asset_ids", self.sn1.with_user(self.stock_user).read()[0])
        # Creates a lot.
        with Form(Lot) as form:
            form.name = "SN-3"
            form.product_id = self.machine
        sn3 = form.save()
        self.assertEqual(sn3.product_id, self.machine)
        # Receives and delivers a capitalised machine.
        stock_env = self.env(user=self.stock_user)
        self._receive(self.sn1, stock_env)
        self._move(self.sn1, self.stock_loc, self.customer_loc, stock_env)
        self.assertTrue(self._sold(self.asset1))

    def test_accounting_and_stock_user_sees_the_assets_on_the_lot(self):
        both = new_test_user(
            self.env,
            login="qs_sla_both",
            groups="base.group_user,stock.group_stock_user,account.group_account_invoice",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        lot = self.sn1.with_user(both)
        self.assertIn("qs_asset_ids", Form(lot)._view["fields"])
        self.assertEqual(lot.qs_asset_ids, self.asset1)

    def test_lot_shows_only_the_assets_the_user_may_read(self):
        shared = self.Lot.create({"name": "SN-S", "product_id": self.machine.id})
        asset_a = self._asset(self.company_data, self.profile_a, "Excavator A", shared)
        asset_b = self._asset(self.other_data, self.profile_b, "Excavator B", shared)
        both = new_test_user(
            self.env,
            login="qs_sla_both_a",
            groups="base.group_user,stock.group_stock_user,account.group_account_invoice",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        lot = shared.with_user(both)
        self.assertEqual(lot.qs_asset_ids, asset_a)
        with Form(lot) as form:
            self.assertEqual(form.qs_asset_ids.ids, asset_a.ids)
        both_env = self._env_of(self.company_a | self.company_b)
        self.assertEqual(shared.with_env(both_env).qs_asset_ids, asset_a | asset_b)

    def test_lot_assets_follow_the_user_and_companies_in_one_transaction(self):
        shared = self.Lot.create({"name": "SN-S", "product_id": self.machine.id})
        asset_a = self._asset(self.company_data, self.profile_a, "Excavator A", shared)
        asset_b = self._asset(self.other_data, self.profile_b, "Excavator B", shared)
        accountant_a = new_test_user(
            self.env,
            login="qs_sla_accountant_a",
            groups="base.group_user,account.group_account_invoice",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        # Read first by a user allowed in both companies, then by a company-A accountant,
        # then with company A only: no invalidation by hand in between.
        both_env = self._env_of(self.company_a | self.company_b)
        self.assertEqual(shared.with_env(both_env).qs_asset_ids, asset_a | asset_b)
        self.assertEqual(shared.with_user(accountant_a).qs_asset_ids, asset_a)
        self.assertEqual(
            shared.with_env(self._env_of(self.company_a)).qs_asset_ids, asset_a
        )
