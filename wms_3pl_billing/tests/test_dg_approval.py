# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""The general manager approves a 3PL contract alone, and his confirmation of
a checked 3PL invoice posts it (decision of 15 October 2026; CDC §8.3 step 8,
§12.2)."""

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from ..models._evidence_capability import with_evidence_write_capability
from .common_invoice_generation import TestWmsInvoiceGenerationBase

NOT_POSTABLE = "cannot be posted"
# Accounting state, 3PL state: not posted, checked by the Resp. Admin only.
CHECKED = ("draft", "validated")


def _states(move):
    return move.state, move.x_wms_validation_state


def _invoice_figures(move):
    """Totals and lines: what an approval never changes."""
    return (
        move.amount_untaxed,
        move.amount_tax,
        move.amount_total,
        [
            (line.product_id, line.quantity, line.price_unit, line.tax_ids)
            for line in move.invoice_line_ids
        ],
    )


@tagged("post_install", "-at_install")
class TestDgApproval(TestWmsInvoiceGenerationBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        # Accounting administrator too, so that only the billing rule, never
        # the access rights on contracts and invoices, tells the two apart.
        cls.finance = new_test_user(
            cls.env,
            login="dg_approval_finance",
            groups="base.group_user,wms_security.group_finance,"
            "account.group_account_manager",
            company_id=company.id,
        )
        cls.dg = new_test_user(
            cls.env,
            login="dg_approval_dg",
            groups="base.group_user,wms_3pl_billing.group_dg,"
            "account.group_account_manager",
            company_id=company.id,
        )

    def _assert_tracked_by(self, record, user, label):
        """The chatter keeps who moved the state to ``label``, and when."""
        self.env.cr.flush()  # runs the tracking precommit hooks
        messages = record.message_ids.filtered(
            lambda message: message.author_id == user.partner_id
            and label in str(message.body)
        )
        self.assertTrue(messages, "no tracked '%s' by %s" % (label, user.login))
        self.assertTrue(messages[0].date)

    def _draft_invoice(self):
        self.contract.with_user(self.dg).action_wms_validate()
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertEqual(_states(move), ("draft", "draft"))
        return move

    def _checked_invoice(self):
        move = self._draft_invoice()
        move.with_user(self.finance).action_wms_invoice_validate()
        self.assertEqual(move.x_wms_validation_state, "validated")
        return move

    def _assert_no_path_posts(self, move):
        """Every way Odoo posts an entry stops at the approval gate."""
        paths = {
            "Confirm button": lambda m: m.action_post(),
            "list Post action": lambda m: m.action_validate_moves_with_confirmation(),
            "Post wizard": lambda m: m.env["validate.account.move"]
            .with_context(active_model="account.move", active_ids=m.ids)
            .create({"force_post": True})
            .validate_move(),
            "autopost cron": lambda m: m._post(),
            "direct posting": lambda m: m._post(soft=False),
            "state write": lambda m: m.write({"state": "posted"}),
        }
        for path, post in paths.items():
            for target in (move.with_user(self.dg), move.sudo()):
                with (
                    self.subTest(path=path, user=target.env.user.login),
                    self.assertRaisesRegex(UserError, NOT_POSTABLE),
                ):
                    post(target)
        self.assertEqual(move.state, "draft")

    # ── Contract ───────────────────────────────────────────────────────────

    def test_dg_approves_a_draft_contract_in_one_action(self):
        self.assertTrue(self.finance.has_group("wms_3pl_billing.group_resp_admin"))
        self.assertFalse(self.finance.has_group("wms_3pl_billing.group_dg"))
        self.assertEqual(self.contract.x_wms_validation_state, "draft")
        with self.assertRaises(UserError):
            self.contract.with_user(self.finance).action_wms_validate()
        self.assertEqual(self.contract.x_wms_validation_state, "draft")

        self.contract.with_user(self.dg).action_wms_validate()

        self.assertEqual(self.contract.x_wms_validation_state, "validated")
        self._assert_tracked_by(self.contract, self.dg, "Approved (DG)")
        self.assertEqual(
            self.contract._fields["x_wms_validation_state"].get_values(self.env),
            ["draft", "validated"],
            "one approval: no state between draft and approved",
        )
        with self.assertRaises(UserError):
            self.contract.with_user(self.dg).action_wms_validate()

    def test_only_the_dg_resets_an_approved_contract(self):
        self.contract.with_user(self.dg).action_wms_validate()
        with self.assertRaises(UserError):
            self.contract.with_user(self.finance).action_wms_reset_draft()
        self.assertEqual(self.contract.x_wms_validation_state, "validated")
        self.contract.with_user(self.dg).action_wms_reset_draft()
        self.assertEqual(self.contract.x_wms_validation_state, "draft")

    def test_a_contract_is_never_created_already_approved(self):
        """Seule l'approbation du DG pose l'état approuvé : ni la valeur
        explicite, ni un défaut de contexte ou enregistré (ir.default)."""
        Contract = self.env["contract.contract"].with_user(self.finance)
        values = {"name": "Created approved", "partner_id": self.owner.id}
        forged = "3PL contract billing state cannot be forged directly"
        self.assertEqual(Contract.create(values).x_wms_validation_state, "draft")
        with self.assertRaisesRegex(UserError, forged):
            Contract.create(dict(values, x_wms_validation_state="validated"))
        with self.assertRaisesRegex(UserError, forged):
            Contract.with_context(
                default_x_wms_validation_state="validated"
            ).create(values)
        self.env["ir.default"].set(
            "contract.contract", "x_wms_validation_state", "validated"
        )
        with self.assertRaisesRegex(UserError, forged):
            Contract.create(values)
        # Le chemin réservé reste ouvert.
        approved = with_evidence_write_capability(Contract).create(values)
        self.assertEqual(approved.x_wms_validation_state, "validated")

    def test_month_end_bills_the_approved_contract_and_skips_a_draft_one(self):
        draft_owner = self.env["res.partner"].create({"name": "Draft contract owner"})
        draft_contract = self.env["contract.contract"].create(
            {
                "name": "Draft 3PL contract",
                "partner_id": draft_owner.id,
                "company_id": self.env.company.id,
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": draft_contract.id,
                "tariff_model": "storage",
                "rate_storage": 10.0,
            }
        ).action_validate()
        self.env["contract.line"].create(
            {
                "contract_id": draft_contract.id,
                "product_id": self.product.id,
                "name": "Draft contract storage",
                "qty_type": "wms_storage",
                "price_unit": 10.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        self._wms_pallets(4, owner=draft_owner)
        self.contract.with_user(self.dg).action_wms_validate()

        self.env["contract.contract"].action_wms_billing_month_end()

        period_start, period_end = self._billed_month_period()
        Move = self.env["account.move"]
        self.assertTrue(
            Move.search(
                [
                    ("x_wms_contract_id", "=", self.contract.id),
                    ("x_wms_period_start", "=", period_start),
                    ("x_wms_period_end", "=", period_end),
                ]
            ),
            "the contract approved by the DG is billed",
        )
        self.assertFalse(
            Move.search_count([("x_wms_contract_id", "=", draft_contract.id)]),
            "a draft contract is not billed",
        )

    def test_only_the_dg_runs_the_month_end_billing(self):
        """La facturation de fin de mois est réservée au DG et à sa tâche
        planifiée, qui tourne en superutilisateur : ni le Resp. Admin ni le
        comptable, administrateurs comptables, ne la lancent."""
        self.contract.with_user(self.dg).action_wms_validate()
        accountant = new_test_user(
            self.env,
            login="dg_approval_accountant",
            groups="base.group_user,account.group_account_manager",
            company_id=self.env.company.id,
        )
        Contract = self.env["contract.contract"]
        Move = self.env["account.move"]
        billed = [("x_wms_contract_id", "=", self.contract.id)]
        for user in (self.finance, accountant):
            with self.assertRaisesRegex(AccessError, "month-end billing"):
                Contract.with_user(user).action_wms_billing_month_end()
            self.assertFalse(Move.search_count(billed), user.login)

        result = Contract.with_user(self.dg).action_wms_billing_month_end()

        self.assertEqual(result["error_count"], 0)
        self.assertTrue(Move.search_count(billed), "the DG bills the month")
        cron = self.env.ref("wms_3pl_billing.ir_cron_wms_billing_month_end")
        self.assertEqual(cron.code.strip(), "model.action_wms_billing_month_end()")
        self.assertEqual(cron.user_id, self.env.ref("base.user_root"))

    # ── Invoice ────────────────────────────────────────────────────────────

    def test_dg_confirmation_posts_the_checked_invoice(self):
        move = self._checked_invoice()
        figures = _invoice_figures(move)
        with self.assertRaises(UserError):
            move.with_user(self.finance).action_wms_invoice_confirm()
        self.assertEqual(_states(move), CHECKED)

        move.with_user(self.dg).action_wms_invoice_confirm()

        self.assertEqual(_states(move), ("posted", "invoiced"))
        self.assertEqual(_invoice_figures(move), figures)
        self._assert_tracked_by(move, self.dg, "Invoiced (DG confirmed)")

    def test_an_unchecked_invoice_is_neither_confirmed_nor_posted(self):
        move = self._draft_invoice()
        with self.assertRaises(UserError):
            move.with_user(self.dg).action_wms_invoice_confirm()
        self._assert_no_path_posts(move)
        self.assertEqual(move.x_wms_validation_state, "draft")

    def test_a_checked_invoice_is_posted_only_by_the_dg_confirmation(self):
        move = self._checked_invoice()
        self._assert_no_path_posts(move)
        self.assertEqual(move.x_wms_validation_state, "validated")

    def test_a_posting_error_leaves_the_invoice_checked_not_approved(self):
        move = self._checked_invoice()
        # An archived income account: one of Odoo's own posting checks.
        move.invoice_line_ids.account_id.active = False
        # No assertRaises here: its savepoint would hide whether the
        # confirmation rolls back its own approval.
        try:
            move.with_user(self.dg).action_wms_invoice_confirm()
        except UserError as error:
            self.assertIn("archived", str(error))
        else:
            self.fail("an archived account must stop the posting")

        self.assertEqual(_states(move), CHECKED)
        move.invalidate_recordset()
        self.assertEqual(_states(move), CHECKED)
        self.env.cr.flush()
        self.assertFalse(
            move.message_ids.filtered(
                lambda message: "Invoiced (DG confirmed)" in str(message.body)
            ),
            "a failed posting records no approval",
        )

    def test_a_posted_3pl_invoice_is_never_reset_even_by_the_dg(self):
        """A posted 3PL invoice is corrected by "Reverse and create invoice":
        its replacement goes through the check and the DG approval again."""
        move = self._checked_invoice()
        move.with_user(self.dg).action_wms_invoice_confirm()
        self.assertEqual(_states(move), ("posted", "invoiced"))

        with self.assertRaises(UserError):
            move.with_user(self.finance).button_draft()
        with self.assertRaisesRegex(UserError, "cannot be reset to draft"):
            move.with_user(self.dg).button_draft()

        self.assertEqual(_states(move), ("posted", "invoiced"))

    def test_a_direct_reset_write_is_refused_too(self):
        move = self._checked_invoice()
        move.with_user(self.dg).action_wms_invoice_confirm()
        with self.assertRaises(UserError):
            move.with_user(self.finance).write({"state": "draft"})
        with self.assertRaisesRegex(UserError, "cannot be reset to draft"):
            move.with_user(self.dg).write({"state": "draft"})

        self.assertEqual(_states(move), ("posted", "invoiced"))

    def test_a_plain_invoice_is_not_gated(self):
        """Only 3PL invoices wait for the DG: an ordinary invoice posts as usual."""
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.owner.id,
                "invoice_date": self.period_end,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "quantity": 1.0,
                            "price_unit": 5.0,
                        }
                    )
                ],
            }
        )
        move.with_user(self.finance).action_post()
        self.assertEqual(move.state, "posted")

    def test_an_approved_contract_keeps_its_company_journal_and_currency(self):
        """With a chart of accounts and a sales journal, rewriting the current
        company of an approved 3PL contract, as a non-validator, changes
        nothing and is refused by neither the rate rule nor the currency check."""
        accountant = new_test_user(
            self.env,
            login="dg_approval_same_company",
            groups="base.group_user,account.group_account_manager",
            company_id=self.env.company.id,
        )
        self.assertFalse(accountant.has_group("wms_security.group_tariff_validate"))
        if self.contract.x_wms_validation_state == "draft":
            self.contract.action_wms_validate()
        journal = self.contract.journal_id
        self.assertEqual(journal.type, "sale")
        self.assertEqual(self.contract.currency_id, self.env.company.currency_id)

        self.contract.with_user(accountant).write(
            {"company_id": self.env.company.id, "name": "QA 3PL Contract renamed"}
        )

        self.assertEqual(self.contract.name, "QA 3PL Contract renamed")
        self.assertEqual(self.contract.journal_id, journal)
        self.assertEqual(self.contract.currency_id, self.env.company.currency_id)

    def test_a_validator_moves_an_approved_contract_to_another_company(self):
        """A tariff validator moves an approved, tariffed 3PL contract to a
        second company with its own chart of accounts and sales journal: the
        move passes and the contract takes that company's currency."""
        other_data = self.setup_other_company(name="Same currency billing company")
        other_company = other_data["company"]
        self.assertTrue(other_data["default_journal_sale"])
        self.assertEqual(other_data["currency"], self.env.company.currency_id)
        both = self.env.company | other_company
        validator = new_test_user(
            self.env,
            login="dg_approval_move_validator",
            groups="base.group_user,account.group_account_manager,"
            "wms_security.group_tariff_validate",
            company_id=self.env.company.id,
            company_ids=[Command.set(both.ids)],
        )
        owner = self.env["res.partner"].create({"name": "Moved contract owner"})
        contract, _line = self._create_storage_contract(
            self.company_data, owner, self.product, "Moved contract", self.period_start
        )
        self.assertEqual(contract.x_wms_validation_state, "validated")
        self.assertTrue(contract.wms_tariff_config_ids)

        contract.with_user(validator).with_context(allowed_company_ids=both.ids).write(
            {"company_id": other_company.id}
        )

        self.assertEqual(contract.company_id, other_company)
        self.assertEqual(contract.currency_id, other_company.currency_id)
