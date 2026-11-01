# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The DG runs the month-end billing by hand from its menu (decision of
Rachid, 26 October 2026; audit of 23 October, item 10): same month-end as
the scheduled task, its counts shown to the user, no second invoice when run
twice, out of reach of anyone else."""

from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common_invoice_generation import TestWmsInvoiceGenerationBase


@tagged("post_install", "-at_install")
class TestMonthEndManualRun(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cls.dg = new_test_user(
            cls.env,
            login="month_end_manual_dg",
            groups="base.group_user,wms_3pl_billing.group_dg,"
            "account.group_account_manager",
            company_id=company.id,
        )
        cls.finance = new_test_user(
            cls.env,
            login="month_end_manual_finance",
            groups="base.group_user,wms_security.group_finance,"
            "account.group_account_manager",
            company_id=company.id,
        )
        cls.action = cls.env.ref("wms_3pl_billing.action_wms_billing_month_end_manual")
        cls.menu = cls.env.ref("wms_3pl_billing.menu_wms_billing_month_end_manual")
        cls.billed = [("x_wms_contract_id", "=", cls.contract.id)]

    def _run_as(self, user):
        return self.action.with_user(user).run()

    def test_dg_runs_the_month_end_and_reads_its_counts(self):
        self.contract.with_user(self.dg).action_wms_validate()

        notification = self._run_as(self.dg)

        Move = self.env["account.move"]
        self.assertEqual(Move.search_count(self.billed), 1, "the DG bills the month")
        self.assertEqual(notification["tag"], "display_notification")
        params = notification["params"]
        self.assertEqual(params["type"], "success")
        self.assertIn(
            "1 invoice(s) created, 0 contract(s) in error, for %s."
            % self.env.company.name,
            params["message"],
        )

        again = self._run_as(self.dg)

        self.assertEqual(
            Move.search_count(self.billed), 1, "a second run bills the month once"
        )
        self.assertIn("0 invoice(s) created", again["params"]["message"])

    def test_dg_reads_which_contract_failed_and_why(self):
        """The DG does not read the server log: each contract in error is named
        in the message, with its client, its month and its cause."""
        self.contract.with_user(self.dg).action_wms_validate()
        Contract = type(self.env["contract.contract"])
        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with (
            patch.object(
                Contract,
                "_wms_bill_contract_month",
                side_effect=UserError("QA tariff of the month not approved"),
            ),
            self.assertLogs(logger, "ERROR"),
        ):
            notification = self._run_as(self.dg)

        params = notification["params"]
        self.assertEqual(params["type"], "warning")
        self.assertIn(" In error: ", params["message"])
        self.assertIn(
            "%s (%s, "
            % (self.contract.display_name, self.contract.partner_id.display_name),
            params["message"],
        )
        self.assertIn("): QA tariff of the month not approved", params["message"])
        self.assertFalse(self.env["account.move"].search_count(self.billed))

    def test_only_the_dg_sees_and_runs_it(self):
        self.contract.with_user(self.dg).action_wms_validate()
        Menu = self.env["ir.ui.menu"]
        self.assertIn(self.menu.id, Menu.with_user(self.dg)._visible_menu_ids())
        self.assertNotIn(self.menu.id, Menu.with_user(self.finance)._visible_menu_ids())

        with self.assertRaises(AccessError):
            self._run_as(self.finance)
        with self.assertRaisesRegex(AccessError, "month-end billing"):
            self.env["contract.contract"].with_user(
                self.finance
            ).action_wms_billing_month_end_manual()
        self.assertFalse(self.env["account.move"].search_count(self.billed))

    def test_dg_without_stock_rights_bills_its_companies_only(self):
        """The DG holds no stock manager right, yet its run takes the month's
        stock snapshot as the scheduled task does; it bills the companies it
        works in, never another, and says which."""
        self.assertFalse(self.dg.has_group("stock.group_stock_manager"))
        data = self._setup_two_company_month_end_storage(3.0, 7.0)
        Move = self.env["account.move"]

        notification = self._run_as(self.dg)

        snapshot = self.env["wms.stock.snapshot"].search(
            [
                ("date", "=", data["period_end"]),
                ("owner_id", "=", data["owner"].id),
                ("company_id", "=", self.env.company.id),
                ("snapshot_type", "=", "monthly"),
            ]
        )
        self.assertEqual(snapshot.qty, 3.0)
        current_move = Move.search(
            [("x_wms_contract_id", "=", data["current_contract"].id)]
        )
        self.assertEqual(current_move.invoice_line_ids.quantity, 3.0)
        self.assertFalse(
            Move.search_count([("x_wms_contract_id", "=", data["other_contract"].id)]),
            "a company the DG does not work in is left to the scheduled task",
        )
        params = notification["params"]
        self.assertEqual(params["type"], "success")
        self.assertIn(self.env.company.name, params["message"])
        self.assertNotIn(data["other_company"].name, params["message"])

    def test_dg_bills_every_company_it_works_in_not_only_the_selected(self):
        """A company the DG works in but has not ticked in the company switcher
        is billed too: the scheduled task is off by default, it would stay
        unbilled."""
        data = self._setup_two_company_month_end_storage(3.0, 7.0)
        other_company = data["other_company"]
        self.dg.company_ids = [Command.link(other_company.id)]
        Move = self.env["account.move"]

        notification = self.action.with_user(self.dg).with_context(
            allowed_company_ids=[self.env.company.id]
        ).run()

        for contract in (data["current_contract"], data["other_contract"]):
            self.assertEqual(
                Move.search_count([("x_wms_contract_id", "=", contract.id)]), 1
            )
        self.assertIn(other_company.name, notification["params"]["message"])

    def test_scheduled_task_is_unchanged(self):
        cron = self.env.ref("wms_3pl_billing.ir_cron_wms_billing_month_end")
        self.assertEqual(cron.code.strip(), "model.action_wms_billing_month_end()")
        self.assertEqual(cron.user_id, self.env.ref("base.user_root"))
