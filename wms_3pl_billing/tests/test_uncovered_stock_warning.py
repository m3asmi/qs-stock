# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Month-end shows stock held without a storage contract, without billing it."""

import datetime
from unittest.mock import patch

from freezegun import freeze_time

from odoo.tests import new_test_user, tagged

from .common_invoice_generation import TestWmsInvoiceGenerationBase
from .common_received_pallets import create_received_pallets
from .test_wms_3pl_billing import _wms_category_vals


@tagged("post_install", "-at_install")
class TestUncoveredStockWarning(TestWmsInvoiceGenerationBase):
    @classmethod
    def _setup_month_end_snapshot(cls):
        # Keep the invoice's pallet basis, without a synthetic stock snapshot.
        cls._wms_pallets(21)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stock_product = cls.env["product.product"].create({
            "name": "Physical stock for coverage",
            "type": "consu",
            "is_storable": True,
            **_wms_category_vals(cls.env),
        })
        cls._set_physical_stock(cls.owner, 1, datetime.datetime(2026, 5, 1, 9))

    @classmethod
    def _set_physical_stock(
        cls, owner, quantity, at, company=None, package=None, location=None
    ):
        """Inventory move with a real quant and a dated done move line."""
        company = company or cls.env.company
        stock = location or cls.env["stock.warehouse"].search([
            ("company_id", "=", company.id),
        ], limit=1).lot_stock_id
        Quants = cls.env["stock.quant"].with_company(company).with_context(
            inventory_mode=True
        )
        domain = [
            ("product_id", "=", cls.stock_product.id),
            ("location_id", "=", stock.id),
            ("owner_id", "=", owner.id),
            ("package_id", "=", package.id if package else False),
        ]
        quant = Quants.search(domain, limit=1)
        if not quant:
            quant = Quants.create({
                "product_id": cls.stock_product.id,
                "location_id": stock.id,
                "owner_id": owner.id,
                "package_id": package.id if package else False,
            })
        quant.inventory_quantity = quantity
        quant._apply_inventory(date=at)
        return quant

    def setUp(self):
        super().setUp()
        self.env.company.wms_3pl = True

    def _run(self):
        with freeze_time("2026-06-01 12:00:00"):
            return self.env["contract.contract"].action_wms_billing_month_end(
                companies=self.env.company
            )

    def _mails(self):
        return self.env["mail.mail"].search([
            ("model", "=", "res.company"),
            ("res_id", "=", self.env.company.id),
        ])

    def _broken_stock_check(self, _company, _start, _end):
        # PostgreSQL marks the transaction failed until the savepoint rolls
        # back: this proves the warning cannot abort later invoice writes.
        self.env.cr.execute("SELECT 1 / 0")

    def test_expired_contract_stock_is_listed_without_invoice(self):
        self.contract.wms_date_end = datetime.date(2026, 4, 30)
        self.owner.name = "Owner <uncovered>"

        result = self._run()

        self.assertEqual(result["created_count"], 0)
        self.assertEqual(result["uncovered_stock_count"], 1)
        self.assertIn("Owner &lt;uncovered&gt;", self._mails().body_html)
        self.assertFalse(self.env["account.move"].search([
            ("x_wms_contract_id", "=", self.contract.id),
        ]))

    def test_covering_contract_stock_is_not_listed(self):
        self.contract.action_wms_validate()

        result = self._run()

        self.assertEqual(result["uncovered_stock_count"], 0)
        move = self.env["account.move"].search([
            ("x_wms_contract_id", "=", self.contract.id),
        ])
        self.assertEqual(result["created_count"], 1)
        self.assertEqual(sum(move.invoice_line_ids.mapped("price_subtotal")), 210.0)

    def test_partly_covered_month_is_listed(self):
        self.contract.wms_date_start = datetime.date(2026, 5, 15)
        self.contract.action_wms_validate()

        result = self._run()

        self.assertEqual(result["uncovered_stock_count"], 1)
        self.assertEqual(result["created_count"], 1)
        self.assertIn(self.owner.name, self._mails().body_html)

    def test_no_eligible_contract_still_reports_stock_without_invoice(self):
        self.contract.active = False

        result = self._run()

        self.assertEqual(result["created_count"], 0)
        self.assertEqual(result["uncovered_stock_count"], 1)
        self.assertIn(self.owner.name, self._mails().body_html)

    def test_scheduled_run_reports_stock_without_any_eligible_contract(self):
        self.contract.active = False
        self.env.company.wms_month_end_auto = True

        with freeze_time("2026-06-01 12:00:00"):
            result = self.env["contract.contract"].action_wms_billing_month_end()

        self.assertEqual(result["uncovered_stock_count"], 1)
        self.assertIn(self.owner.name, self._mails().body_html)

    def test_failed_stock_check_is_visible_without_invoice(self):
        self.contract.active = False
        Contract = type(self.env["contract.contract"])

        with patch.object(
            Contract, "_wms_uncovered_stock_owners", self._broken_stock_check
        ):
            result = self._run()

        self.assertEqual(result["created_count"], 0)
        self.assertEqual(
            result["uncovered_stock_report_failures"],
            [self.env.company.display_name],
        )
        self.assertEqual(result["notified"], 1)
        self.assertIn("coverage check failed", self._mails().body_html)

    def test_failed_stock_check_does_not_cancel_covered_invoice(self):
        self.contract.action_wms_validate()
        Contract = type(self.env["contract.contract"])

        with patch.object(
            Contract, "_wms_uncovered_stock_owners", self._broken_stock_check
        ):
            result = self._run()

        move = self.env["account.move"].search([
            ("x_wms_contract_id", "=", self.contract.id),
        ])
        self.assertEqual(result["created_count"], 1)
        self.assertEqual(sum(move.invoice_line_ids.mapped("price_subtotal")), 210.0)
        self.assertEqual(result["notified"], 1)

    def test_manual_dg_notice_names_the_uncovered_owner(self):
        self.contract.active = False
        dg = new_test_user(
            self.env,
            login="uncovered_stock_dg",
            groups="base.group_user,wms_3pl_billing.group_dg",
            company_id=self.env.company.id,
        )

        with freeze_time("2026-06-01 12:00:00"):
            notice = self.env["contract.contract"].with_user(
                dg
            ).action_wms_billing_month_end_manual()

        self.assertEqual(notice["params"]["type"], "warning")
        self.assertIn(self.owner.name, notice["params"]["message"])
        self.assertIn("2026", notice["params"]["message"])

    def test_manual_dg_notice_shows_failed_stock_check(self):
        self.contract.active = False
        dg = new_test_user(
            self.env,
            login="failed_stock_check_dg",
            groups="base.group_user,wms_3pl_billing.group_dg",
            company_id=self.env.company.id,
        )
        Contract = type(self.env["contract.contract"])

        with (
            freeze_time("2026-06-01 12:00:00"),
            patch.object(
                Contract, "_wms_uncovered_stock_owners", self._broken_stock_check
            ),
        ):
            notice = self.env["contract.contract"].with_user(
                dg
            ).action_wms_billing_month_end_manual()

        self.assertEqual(notice["params"]["type"], "warning")
        self.assertIn("coverage check failed", notice["params"]["message"])

    def test_pallet_shipped_during_month_still_counts(self):
        other = self.env["res.partner"].create({"name": "Departed owner"})
        self._set_physical_stock(other, 1, datetime.datetime(2026, 5, 5, 9))
        self._set_physical_stock(other, 0, datetime.datetime(2026, 5, 10, 9))
        pallet = self._wms_pallets(
            1, owner=other, received_on=datetime.datetime(2026, 5, 5, 9)
        )
        pallet.write({
            "state": "shipped",
            "wms_exit_datetime": datetime.datetime(2026, 5, 10, 9),
        })

        rows = self.env["contract.contract"]._wms_uncovered_stock_owners(
            self.env.company, self.period_start, self.period_end
        )

        self.assertEqual([row["owner"] for row in rows], [other.display_name])
        self.assertEqual(rows[0]["first_day"], datetime.date(2026, 5, 5))

    def test_received_draft_counts_but_never_received_draft_does_not(self):
        self.contract.action_wms_validate()
        received_owner = self.env["res.partner"].create({"name": "Received draft owner"})
        announced_owner = self.env["res.partner"].create({"name": "Announced owner"})
        product = self.stock_product
        received_on = datetime.datetime(2026, 5, 10, 9)
        pallet = create_received_pallets(self.env["wms.pallet"], [{
            "state": "draft",
            "owner_id": received_owner.id,
            "product_id": product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "reception_datetime": received_on,
            "company_id": self.env.company.id,
        }])
        self._set_physical_stock(
            received_owner, 1, received_on, package=pallet.package_id
        )
        pallet._wms_store_received(received_on)
        pallet.write({"state": "draft"})
        announced = create_received_pallets(self.env["wms.pallet"], [{
            "state": "draft",
            "owner_id": announced_owner.id,
            "product_id": product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "reception_datetime": received_on,
            "company_id": self.env.company.id,
        }])
        self.assertEqual(pallet.state, "draft")
        self.assertEqual(announced.state, "draft")
        self.assertEqual(pallet._wms_with_received_history(), pallet)
        self.assertFalse(announced._wms_with_received_history())

        with freeze_time("2026-06-01 12:00:00"):
            notice = self.env["contract.contract"].action_wms_billing_month_end_manual()

        self.assertEqual(notice["params"]["type"], "warning")
        self.assertIn(received_owner.name, notice["params"]["message"])
        self.assertNotIn(announced_owner.name, notice["params"]["message"])
        self.assertIn(received_owner.name, self._mails().body_html)
        self.assertNotIn(announced_owner.name, self._mails().body_html)
        move = self.env["account.move"].search([
            ("x_wms_contract_id", "=", self.contract.id),
        ])
        self.assertEqual(sum(move.invoice_line_ids.mapped("price_subtotal")), 210.0)

    def test_unpacked_goods_left_in_stock_after_pallet_exit_are_reported(self):
        self.contract.action_wms_validate()
        other = self.env["res.partner"].create({"name": "Unpacked owner"})
        received_on = datetime.datetime(2026, 4, 15, 9)
        pallet = create_received_pallets(self.env["wms.pallet"], [{
            "state": "draft",
            "owner_id": other.id,
            "product_id": self.stock_product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "reception_datetime": received_on,
            "company_id": self.env.company.id,
        }])
        self._set_physical_stock(other, 1, received_on, package=pallet.package_id)
        pallet._wms_store_received(received_on)
        with freeze_time("2026-04-20 09:00:00"):
            pallet.package_id.unpack()
        self.assertEqual(pallet.state, "depleted")
        self.assertLess(pallet.wms_exit_datetime, datetime.datetime(2026, 5, 1))
        self.assertTrue(self.env["stock.quant"].search([
            ("owner_id", "=", other.id),
            ("package_id", "=", False),
            ("quantity", ">", 0),
        ]))

        result = self._run()

        self.assertEqual(result["uncovered_stock_count"], 1)
        self.assertEqual(result["uncovered_stock"][0]["first_day"], self.period_start)
        self.assertIn(other.name, self._mails().body_html)
        move = self.env["account.move"].search([
            ("x_wms_contract_id", "=", self.contract.id),
        ])
        self.assertEqual(sum(move.invoice_line_ids.mapped("price_subtotal")), 210.0)

    def test_april_departure_and_june_return_do_not_create_may_stock(self):
        self.contract.action_wms_validate()
        other = self.env["res.partner"].create({"name": "June return owner"})
        received_on = datetime.datetime(2026, 1, 10, 9)
        pallet = create_received_pallets(self.env["wms.pallet"], [{
            "state": "draft",
            "owner_id": other.id,
            "product_id": self.stock_product.id,
            "carton_qty": 1,
            "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
            "reception_datetime": received_on,
            "company_id": self.env.company.id,
        }])
        self._set_physical_stock(other, 1, received_on, package=pallet.package_id)
        pallet._wms_store_received(received_on)
        with freeze_time("2026-04-10 09:00:00"):
            self._set_physical_stock(
                other, 0, datetime.datetime(2026, 4, 10, 9),
                package=pallet.package_id,
            )
            pallet._apply_open_state(0)
        self.assertEqual(pallet.state, "depleted")
        self.assertLess(pallet.wms_exit_datetime, datetime.datetime(2026, 5, 1))
        with freeze_time("2026-06-01 09:00:00"):
            self._set_physical_stock(
                other, 1, datetime.datetime(2026, 6, 1, 9),
                package=pallet.package_id,
            )
            pallet._apply_open_state(1)
        self.assertEqual(pallet.state, "stored")
        self.assertFalse(pallet.wms_exit_datetime)
        self.assertFalse(any(
            key[0] == other.id for key in self.env["wms.stock.snapshot"].sudo()
            ._compute_qty_at_date(self.period_end)
        ))

        result = self._run()

        self.assertEqual(result["uncovered_stock_count"], 0)
        self.assertNotIn(other.name, self._mails().body_html)

    def test_one_uncovered_day_with_intraday_stock_is_reported(self):
        self.contract.action_wms_validate()
        other = self.env["res.partner"].create({"name": "One day owner"})
        self._set_physical_stock(other, 1, datetime.datetime(2026, 5, 16, 9))
        self._set_physical_stock(other, 0, datetime.datetime(2026, 5, 16, 18))
        moves = self.env["stock.move.line"].search([
            ("owner_id", "=", other.id),
            ("date", ">=", datetime.datetime(2026, 5, 16)),
            ("date", "<", datetime.datetime(2026, 5, 17)),
        ], order="date, id")
        self.assertEqual(
            [
                (move.date, move.quantity_product_uom,
                 move.location_id.usage, move.location_dest_id.usage)
                for move in moves
            ],
            [
                (datetime.datetime(2026, 5, 16, 9), 1.0, "inventory", "internal"),
                (datetime.datetime(2026, 5, 16, 18), 1.0, "internal", "inventory"),
            ],
        )
        contract, _line = self._create_storage_contract(
            self.company_data, other, self.product, "Coverage from May 17",
            datetime.date(2026, 5, 17),
        )
        contract.wms_date_start = datetime.date(2026, 5, 17)

        rows = self.env["contract.contract"]._wms_uncovered_stock_owners(
            self.env.company, self.period_start, self.period_end
        )

        self.assertEqual([row["owner"] for row in rows], [other.display_name])
        self.assertEqual(rows[0]["first_day"], datetime.date(2026, 5, 16))

    def test_month_boundary_uses_company_business_timezone(self):
        self.contract.action_wms_validate()
        self.env.company.partner_id.tz = "Asia/Dubai"
        may_owner = self.env["res.partner"].create({"name": "Local May owner"})
        april_owner = self.env["res.partner"].create({"name": "Local April owner"})
        self._set_physical_stock(
            may_owner, 1, datetime.datetime(2026, 4, 30, 21, 30)
        )
        self._set_physical_stock(
            april_owner, 1, datetime.datetime(2026, 4, 30, 18)
        )
        self._set_physical_stock(
            april_owner, 0, datetime.datetime(2026, 4, 30, 19)
        )

        rows = self.env["contract.contract"]._wms_uncovered_stock_owners(
            self.env.company, self.period_start, self.period_end
        )

        self.assertEqual([row["owner"] for row in rows], [may_owner.display_name])
        self.assertEqual(rows[0]["first_day"], self.period_start)

    def test_archived_empty_bin_preserves_opening_and_month_stock_history(self):
        self.contract.action_wms_validate()
        stock = self.env["stock.warehouse"].search([
            ("company_id", "=", self.env.company.id),
        ], limit=1).lot_stock_id
        bin_location = self.env["stock.location"].create({
            "name": "Archived historical bin",
            "usage": "internal",
            "location_id": stock.id,
            "company_id": self.env.company.id,
        })
        opening_owner = self.env["res.partner"].create({"name": "Opening bin owner"})
        monthly_owner = self.env["res.partner"].create({"name": "Monthly bin owner"})
        self._set_physical_stock(
            opening_owner, 1, datetime.datetime(2026, 4, 20, 9),
            location=bin_location,
        )
        self._set_physical_stock(
            opening_owner, 0, datetime.datetime(2026, 5, 10, 9),
            location=bin_location,
        )
        self._set_physical_stock(
            monthly_owner, 1, datetime.datetime(2026, 5, 5, 9),
            location=bin_location,
        )
        self._set_physical_stock(
            monthly_owner, 0, datetime.datetime(2026, 5, 6, 9),
            location=bin_location,
        )
        bin_location.active = False
        self.assertFalse(bin_location.active)
        self.assertTrue(any(
            key[0] == opening_owner.id and key[1] == bin_location.id
            for key in self.env["wms.stock.snapshot"].sudo().with_context(
                active_test=False
            )._compute_qty_at_date(self.period_start - datetime.timedelta(days=1))
        ))

        rows = self.env["contract.contract"]._wms_uncovered_stock_owners(
            self.env.company, self.period_start, self.period_end
        )

        first_days = {row["owner"]: row["first_day"] for row in rows}
        self.assertEqual(first_days, {
            opening_owner.display_name: self.period_start,
            monthly_owner.display_name: datetime.date(2026, 5, 5),
        })

    def test_negative_opening_position_corrected_to_zero_is_not_stock(self):
        self.contract.action_wms_validate()
        self.stock_product.allow_negative_stock = True
        negative_owner = self.env["res.partner"].create({"name": "Negative owner"})
        positive_owner = self.env["res.partner"].create({"name": "Positive owner"})
        self._set_physical_stock(
            negative_owner, -5, datetime.datetime(2026, 4, 20, 9)
        )
        self._set_physical_stock(
            positive_owner, 1, datetime.datetime(2026, 4, 20, 9)
        )
        Snapshot = self.env["wms.stock.snapshot"].sudo().with_context(
            active_test=False
        )
        normal_opening = Snapshot._compute_qty_at_date(
            self.period_start - datetime.timedelta(days=1)
        )
        self.assertFalse(any(key[0] == negative_owner.id for key in normal_opening))
        self.assertEqual(
            sum(qty for key, qty in normal_opening.items()
                if key[0] == positive_owner.id),
            1,
        )
        signed_opening = Snapshot._compute_qty_at_date(
            self.period_start - datetime.timedelta(days=1), include_negative=True
        )
        self.assertEqual(
            sum(qty for key, qty in signed_opening.items()
                if key[0] == negative_owner.id),
            -5,
        )
        self.assertEqual(
            sum(qty for key, qty in signed_opening.items()
                if key[0] == positive_owner.id),
            1,
        )
        self._set_physical_stock(
            negative_owner, 0, datetime.datetime(2026, 5, 10, 9)
        )

        rows = self.env["contract.contract"]._wms_uncovered_stock_owners(
            self.env.company, self.period_start, self.period_end
        )

        self.assertEqual([row["owner"] for row in rows], [positive_owner.display_name])
        self.assertEqual(rows[0]["first_day"], self.period_start)

    def test_partial_contract_covers_all_actual_stock_days(self):
        other = self.env["res.partner"].create({"name": "Later arrival owner"})
        self._set_physical_stock(other, 1, datetime.datetime(2026, 5, 16, 9))
        self._wms_pallets(
            1, owner=other, received_on=datetime.datetime(2026, 5, 16, 9)
        )
        contract, _line = self._create_storage_contract(
            self.company_data, other, self.product, "Later arrival", datetime.date(2026, 5, 15)
        )
        contract.wms_date_start = datetime.date(2026, 5, 15)

        rows = self.env["contract.contract"]._wms_uncovered_stock_owners(
            self.env.company, self.period_start, self.period_end
        )

        self.assertFalse(rows)

    def test_other_company_stock_is_not_in_this_company_report(self):
        other_company = self.env["res.company"].create({
            "name": "Other uncovered company", "wms_3pl": True,
        })
        self.env["stock.warehouse"].create({
            "name": "Other uncovered warehouse", "code": "OUC",
            "company_id": other_company.id,
        })
        self._wms_pallets(
            1,
            owner=self.owner,
            company=other_company,
            received_on=datetime.datetime(2026, 5, 5, 9),
        )
        self._set_physical_stock(
            self.owner, 1, datetime.datetime(2026, 5, 5, 9), company=other_company
        )
        Contract = self.env["contract.contract"]

        current = Contract._wms_uncovered_stock_owners(
            self.env.company, self.period_start, self.period_end
        )
        other = Contract._wms_uncovered_stock_owners(
            other_company, self.period_start, self.period_end
        )

        self.assertFalse(current)
        self.assertEqual([row["owner"] for row in other], [self.owner.display_name])
