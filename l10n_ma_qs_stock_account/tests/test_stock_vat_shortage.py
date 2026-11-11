from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, tagged

from .common import StockMaCommon

SHORTAGE = "l10n_ma.stock.vat.shortage"


@tagged("post_install", "-at_install")
class TestStockVatShortage(StockMaCommon):
    """VAT of stock shortages (purchase and logistics specification MA-2 (c), SAA-5.4.3, D-3;
    tasks/FEAT-20-stock-valorise-ma-2.md): the VAT really deducted on the entries that covered an
    unjustified shortage, paid share of each bill and prorata of the year of each payment included,
    reversed by a draft entry debiting the purchase and crediting 4455.

    The stock of MA-2 (c): 40 units in on 1 March without VAT (supplier not liable), 60 on 1 April
    at 25.00 with the 20 % VAT due on payment, 5.00 deducted a unit."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vat_20, cls.vat_10 = cls._vat_ready()
        cls.company.write({"qs_inventory_recount_threshold": 100.0})
        cls.fifo = cls._category("Marchandises FIFO", method="fifo", account=cls._account("pcg_3111"))
        cls.average = cls._category("Marchandises CMUP", account=cls._account("pcg_3111"))
        cls.loss = cls.env["stock.location"].create(
            {"name": "Pertes", "usage": "inventory", "company_id": cls.company.id})
        cls.scrap_loc = cls.env["stock.location"].create(
            {"name": "Rebut", "usage": "inventory", "company_id": cls.company.id})
        reasons = cls.env["qs.stock.variance.reason"]
        cls.unjustified = reasons.create({"name": "Manquant constaté", "company_id": cls.company.id})
        cls.justified = reasons.create({
            "name": "Destruction avec procès-verbal", "justifies_shortage": True,
            "company_id": cls.company.id,
        })
        cls.manager = cls._user("ma_vat_manager", "account.group_account_manager")
        cls.accountant = cls._user("ma_vat_accountant", "account.group_account_user")
        cls.journal = cls.env["account.chart.template"].with_company(cls.company).ref("general")

    # ------------------------------------------------------------------ helpers

    def _stock(self, product, first_taxes=None, first_price=10.0, year=2026, paid_on=None):
        """The stock of MA-2 (c): 40 units on 1 March, 60 on 1 April at 5.00 of VAT a unit, each
        bill paid in full (on `paid_on`, its invoice date by default)."""
        entries = []
        for month, quantity, price, taxes in ((3, 40, first_price, first_taxes), (4, 60, 25.0, self.vat_20)):
            at = date(year, month, 1)
            order = self._purchase(product, quantity, price, taxes=taxes, at=at)
            bill = self._bill(order, at)
            self._pay(bill, paid_on or at)
            entries.append(order.order_line.move_ids)
        return entries

    def _run(self, date_from, date_to, user=None):
        """« Préparer la pièce » by the accounting manager: the action it returns."""
        wizard = self.env["l10n_ma.stock.vat.shortage.wizard"].with_user(user or self.manager).create({
            "company_id": self.company.id,
            "date_from": date_from,
            "date_to": date_to,
            "journal_id": self.journal.id,
        })
        return wizard.action_l10n_ma_prepare()

    def _entry(self, action):
        self.assertEqual(action["res_model"], "account.move", "the assistant opens its entry")
        return self.env["account.move"].browse(action["res_id"])

    def _rows(self, shortage):
        return self.env[SHORTAGE].search([("shortage_move_id", "in", shortage.ids)])

    def _expected(self, amount):
        """{account code: balance} of an entry reversing `amount`: 6111 / 4455."""
        return {
            self._account("pcg_6111").with_company(self.company).code: amount,
            self._account("pcg_4455").with_company(self.company).code: -amount,
        }

    # ------------------------------------------------------------------ tracing and amount

    def test_fifo_reverses_oldest_entries_and_drafts_entry(self):
        """MA-2 (c), FIFO: a campaign shortage of 50 without a justifying reason leaves the 40 untaxed
        units, then 10 of April: 40 × 0 + 10 × 5 = 50.00, in a draft entry of the period end,
        debit 6111, credit 4455; no prorata entered: 100 %, flagged and noted (D6)."""
        product = self._product("Thon FIFO", self.fifo)
        march, april = self._stock(product)
        shortage = self._count(product, 50, self.unjustified, "2026-05-10 10:00:00")

        entry = self._entry(self._run(date(2026, 5, 1), date(2026, 5, 31)))

        self.assertEqual((entry.state, entry.date, entry.journal_id), ("draft", date(2026, 5, 31), self.journal))
        self.assertEqual(self._lines(entry), self._expected(50.0))
        self.assertIn("ligne 120", entry.narration)
        self.assertIn("Prorata de déduction absent", entry.narration)
        rows = self._rows(shortage)
        self.assertEqual(rows.move_id, entry)
        self.assertEqual(rows.reason_id, self.unjustified)
        self.assertEqual(sum(rows.mapped("quantity")), 50.0, "Σ traced = shortage quantity")
        by_entry = {row.entry_move_id: row for row in rows}
        self.assertEqual((by_entry[march].quantity, by_entry[march].amount), (40.0, 0.0))
        self.assertEqual((by_entry[april].quantity, by_entry[april].unit_tax, by_entry[april].amount),
                         (10.0, 5.0, 50.0))
        self.assertEqual(by_entry[april].bill_line_id, april.purchase_line_id.invoice_lines)
        self.assertEqual(by_entry[april].issue, "default_prorata")

    def test_prorata_of_each_payment_year(self):
        """MA-2 (c): the prorata applicable is the one of the year of each payment, 80 % in 2025,
        not the 50 % of the year of the shortage: 50 × 80 % = 40.00."""
        product = self._product("Thon prorata", self.fifo)
        self._stock(product, year=2025)
        self._prorata(80.0, date(2025, 12, 31))
        self._prorata(50.0, date(2026, 3, 31))
        self._count(product, 50, self.unjustified, "2026-01-15 10:00:00")

        entry = self._entry(self._run(date(2026, 1, 1), date(2026, 1, 31)))

        self.assertEqual(self._lines(entry), self._expected(40.0))
        self.assertNotIn("Prorata de déduction absent", entry.narration)

    def test_fifo_two_rates(self):
        """MA-2 (c): the 40 March units at 10 %, 2.50 deducted a unit: 40 × 2.50 + 10 × 5 = 150.00."""
        product = self._product("Thon deux taux", self.fifo)
        self._stock(product, first_taxes=self.vat_10, first_price=25.0)
        self._count(product, 50, self.unjustified, "2026-05-10 10:00:00")

        self.assertEqual(self._lines(self._entry(self._run(date(2026, 5, 1), date(2026, 5, 31)))),
                         self._expected(150.0))

    def test_average_cost_shares_entries(self):
        """MA-2 (c), average cost, same stock: each entry by its remaining quantity, 20 untaxed and
        30 at 5.00, an average of 3.00 deducted a unit: 150.00."""
        product = self._product("Thon CMUP", self.average)
        march, april = self._stock(product)
        shortage = self._count(product, 50, self.unjustified, "2026-05-10 10:00:00")

        self.assertEqual(self._lines(self._entry(self._run(date(2026, 5, 1), date(2026, 5, 31)))),
                         self._expected(150.0))
        rows = {row.entry_move_id: row.quantity for row in self._rows(shortage)}
        self.assertEqual(rows, {march: 20.0, april: 30.0})

    def test_average_shares_bounded_and_exact(self):
        """D3, review finding 1: four entries of 1 unit and a shortage of 0.02 at precision 0.01. A
        rounded share each and the remainder on the last gave 0.01, 0.01, 0.01, -0.01; the shares
        must stay between 0 and their entry's remaining quantity and add up to 0.02 exactly."""
        self.env.ref("uom.decimal_product_uom").digits = 2
        entries = [self.env["stock.move"].browse(index) for index in range(1, 5)]
        uom = self.env.ref("uom.product_uom_unit")
        cases = (
            ([1.0, 1.0, 1.0, 1.0], 0.02, [0.01, 0.01]),
            ([40.0, 60.0], 50.0, [20.0, 30.0]),
            ([0.03, 0.03, 7.0], 1.01, None),
        )
        for remaining, quantity, expected in cases:
            available = list(zip(entries, remaining, strict=False))
            traced = self.env[SHORTAGE]._l10n_ma_shares(available, quantity, uom)
            left = dict(available)
            for entry, share in traced:
                self.assertTrue(entry, "the stock covers the shortage: every share has its entry")
                self.assertGreater(share, 0.0)
                self.assertLessEqual(share, left[entry])
            self.assertAlmostEqual(sum(share for _entry, share in traced), quantity, places=6)
            if expected:
                self.assertEqual([share for _entry, share in traced], expected)

    def test_lot_traced_to_its_own_entries(self):
        """D3: a shortage of lot B is traced to the entries of lot B (10.00 deducted a unit), never
        to lot A, older (5.00): 5 × 10 = 50.00, where the FIFO of the product would give 25.00."""
        product = self._product("Thon par lot", self.fifo, tracking="lot")
        for month, price, name in ((3, 25.0, "A"), (4, 50.0, "B")):
            at = date(2026, month, 1)
            self._pay(self._bill(self._purchase(product, 10, price, self.vat_20, at=at, lot_name=name), at), at)
        lot_b = self.env["stock.lot"].search([("product_id", "=", product.id), ("name", "=", "B")])
        shortage = self._move(product, 5, self._stock_location(), self.loss, lot=lot_b, at="2026-05-10 10:00:00")

        self.assertEqual(self._lines(self._entry(self._run(date(2026, 5, 1), date(2026, 5, 31)))),
                         self._expected(50.0))
        rows = self._rows(shortage)
        self.assertEqual((rows.lot_id, rows.entry_move_id.lot_ids), (lot_b, lot_b))

    def test_paid_share_of_the_bill(self):
        """MA-2 (c): 10 units missing of a line of 10 carrying 100.00 of VAT, prorata 80 %: unpaid,
        nothing; paid by half, 40.00, not 80.00; paid in full, 80.00."""
        self._prorata(80.0, date(2026, 1, 1))
        expected = {}
        for paid, amount in ((0.0, 0.0), (300.0, 40.0), (600.0, 80.0)):
            product = self._product(f"Thon payé {paid}", self.fifo)
            bill = self._bill(self._purchase(product, 10, 50.0, self.vat_20, at=date(2026, 3, 1)), date(2026, 3, 1))
            if paid:
                self._pay(bill, date(2026, 3, 20), amount=paid)
            expected[self._move(product, 10, self._stock_location(), self.loss, at="2026-04-10 10:00:00")] = amount

        entry = self._entry(self._run(date(2026, 4, 1), date(2026, 4, 30)))

        self.assertEqual(self._lines(entry), self._expected(120.0))
        self.assertEqual({move: sum(self._rows(move).mapped("amount")) for move in expected}, expected)

    def test_period_at_the_time_zone_of_the_company(self):
        """The period runs from its first to its last day at the time zone of the company, here
        Asia/Tokyo (+09), not in UTC nor at the user's: a shortage of 45 on 30 April 20:00 UTC is of
        1 May in Tokyo, of May and not April (40 untaxed units, then 5 × 5.00 = 25.00); one of 4 on
        31 May 16:00 UTC is of 1 June. The same periods for a user at UTC and at Pacific/Honolulu
        (-10), with that zone in the context too."""
        product = self._product("Thon Tokyo", self.fifo)
        self._stock(product)
        self.company.tz = "Asia/Tokyo"
        may_1 = self._move(product, 45, self._stock_location(), self.loss, at="2026-04-30 20:00:00")
        june_1 = self._move(product, 4, self._stock_location(), self.loss, at="2026-05-31 16:00:00")
        periods = {
            (date(2026, 4, 1), date(2026, 4, 30)): self.env["stock.move"],
            (date(2026, 5, 1), date(2026, 5, 31)): may_1,
            (date(2026, 6, 1), date(2026, 6, 30)): june_1,
        }
        for zone in ("UTC", "Pacific/Honolulu"):
            self.manager.tz = zone
            shortages = self.env[SHORTAGE].with_user(self.manager).with_context(tz=zone).sudo()
            for (date_from, date_to), expected in periods.items():
                with self.subTest(zone=zone, period=date_from):
                    self.assertEqual(shortages._l10n_ma_shortages(self.company, date_from, date_to), expected)

        entry = self._entry(self._run(date(2026, 5, 1), date(2026, 5, 31)))

        self.assertEqual(self._lines(entry), self._expected(25.0))
        self.assertEqual(self._rows(may_1).move_id, entry)
        self.assertFalse(self._rows(june_1))

    def test_same_instant_shortages_trace_once(self):
        """D3, shortages by date then id: two shortages of 30 at the same instant do not both take
        the 40 untaxed units; the second takes their last 10, then 20 of April: 100.00."""
        product = self._product("Thon même instant", self.fifo)
        self._stock(product)
        first = self._move(product, 30, self._stock_location(), self.loss, at="2026-05-10 10:00:00")
        second = self._move(product, 30, self._stock_location(), self.loss, at="2026-05-10 10:00:00")

        self.assertEqual(self._lines(self._entry(self._run(date(2026, 5, 1), date(2026, 5, 31)))),
                         self._expected(100.0))
        self.assertEqual(sum(self._rows(first).mapped("amount")), 0.0)
        self.assertEqual(sum(self._rows(second).mapped("amount")), 100.0)

    def test_unpriced_rows_shown_when_nothing_to_book(self):
        """Review finding 3: an entry received without purchase order has no bill, so its shortage is
        unpriced (« Entrée non chiffrée »); nothing is booked, and the assistant opens the flagged rows
        of the run instead of saying there is nothing to reverse."""
        product = self._product("Thon sans facture", self.fifo)
        self._receive(product, 10, 10.0, at="2026-05-01 10:00:00")
        shortage = self._move(product, 4, self._stock_location(), self.loss, at="2026-05-10 10:00:00")

        action = self._run(date(2026, 5, 1), date(2026, 5, 31))

        rows = self._rows(shortage)
        self.assertEqual((rows.issue, rows.amount, rows.move_id), ("no_bill", 0.0, self.env["account.move"]))
        self.assertEqual(action["res_model"], SHORTAGE)
        self.assertEqual(action["domain"], [("id", "in", rows.ids)])

    # ------------------------------------------------------------------ concurrency

    def test_second_run_of_a_company_stops_while_one_runs(self):
        """Review finding 2: a run locks its company row before reading what is booked. When the
        lock is held by another run (simulated here: one transaction cannot hold a lock against
        itself), the run stops with a message and books nothing."""
        product = self._product("Thon concurrent", self.fifo)
        self._stock(product)
        shortage = self._move(product, 50, self._stock_location(), self.loss, at="2026-05-10 10:00:00")
        Company = type(self.env["res.company"])

        with patch.object(Company, "try_lock_for_update", lambda records, **kwargs: records.browse()), \
                self.assertRaisesRegex(UserError, "en cours de calcul"):
            self._run(date(2026, 5, 1), date(2026, 5, 31))

        self.assertFalse(self._rows(shortage))

    # ------------------------------------------------------------------ justification

    def test_justified_shortages_reverse_nothing(self):
        """D1, D8: a campaign variance or a transfer with a reason that justifies the shortage, a
        scrap with a document in its « Procès-verbal de destruction »: nothing is reversed."""
        product = self._product("Thon justifié", self.fifo)
        self._stock(product)
        stock = self._stock_location()
        self._count(product, 90, self.justified, "2026-05-10 10:00:00")
        picking = self.env["stock.picking"].create({
            "picking_type_id": self.env["stock.warehouse"].search(
                [("company_id", "=", self.company.id)], limit=1).out_type_id.id,
            "location_id": stock.id,
            "location_dest_id": self.loss.id,
            "qs_variance_reason_id": self.justified.id,
            "move_ids": [Command.create({
                "product_id": product.id, "product_uom_qty": 5, "uom_id": product.uom_id.id,
                "location_id": stock.id, "location_dest_id": self.loss.id,
            })],
        })
        picking.action_confirm()
        picking.move_ids.quantity = 5
        picking.move_ids.picked = True
        picking.button_validate()
        scrap = self._move(product, 5, stock, self.scrap_loc, at="2026-05-12 10:00:00", scrap=True)
        self._report(scrap)

        action = self._run(date(2026, 5, 1), date(2026, 5, 31))

        self.assertEqual(action.get("tag"), "display_notification")
        self.assertFalse(self.env[SHORTAGE].search([("product_id", "=", product.id)]))

    def test_scrap_without_report_then_rerun(self):
        """D1, D5, D8: a scrap without destruction report is reversed (10 × 5 = 50.00). Run again,
        nothing more; a report added once the entry is posted changes nothing; the draft deleted
        or the entry cancelled, the shortage is computed again."""
        product = self._product("Thon détruit", self.fifo)
        self._stock(product)
        scrap = self._move(product, 50, self._stock_location(), self.scrap_loc,
                           at="2026-05-12 10:00:00", scrap=True)
        period = (date(2026, 5, 1), date(2026, 5, 31))

        draft = self._entry(self._run(*period))
        self.assertEqual(self._lines(draft), self._expected(50.0))
        self.assertEqual(self._run(*period).get("tag"), "display_notification", "nothing more")

        draft.unlink()
        self.assertFalse(self._rows(scrap), "the rows go with their draft entry")
        entry = self._entry(self._run(*period))
        self.assertEqual(self._lines(entry), self._expected(50.0))

        entry.button_cancel()
        entry = self._entry(self._run(*period))
        self.assertEqual(self._rows(scrap).move_id, entry, "the rows of a cancelled entry are replaced")

        entry.action_post()
        self._report(scrap)
        self.assertEqual(self._run(*period).get("tag"), "display_notification", "the posted entry stays")
        self.assertEqual(self._rows(scrap).move_id, entry)

    def test_destruction_report_on_scrap_form(self):
        """D8: « Procès-verbal de destruction » on the scrap form, editable once done, read-only
        once cancelled only, as the native scrap tags."""
        product = self._product("Thon formulaire", self.fifo)
        self._purchase(product, 10, 10.0, at=date(2026, 3, 1))
        done = self._move(product, 1, self._stock_location(), self.scrap_loc, scrap=True)
        cancelled = self.env["stock.move"].create({
            "product_id": product.id, "product_uom_qty": 1, "uom_id": product.uom_id.id,
            "location_id": self._stock_location().id, "location_dest_id": self.scrap_loc.id,
            "is_scrap": True,
        })
        cancelled._action_cancel()

        for move, readonly in ((done, False), (cancelled, True)):
            form = Form(move, view="stock.view_scrap_move_form")
            self.assertEqual(form._get_modifier("l10n_ma_destruction_report_ids", "readonly"), readonly)

    # ------------------------------------------------------------------ companies and rights

    def test_companies(self):
        """Invariant 1: a shortage of another company stays out; a company outside the `ma` chart
        is refused."""
        product = self._product("Thon partagé", self.fifo)
        self._stock(product)
        other = self.main_company
        other_stock = self._stock_location(other)
        other_loss = self.env["stock.location"].create({"name": "Pertes", "usage": "inventory", "company_id": other.id})
        self._move(product, 10, self.supplier_loc, other_stock, company=other, unit_cost=1.0, at="2026-05-01 10:00:00")
        other_shortage = self._move(product, 4, other_stock, other_loss, company=other, at="2026-05-10 10:00:00")
        shortage = self._move(product, 10, self._stock_location(), self.loss, at="2026-05-10 10:00:00")

        self._run(date(2026, 5, 1), date(2026, 5, 31))

        self.assertTrue(self._rows(shortage))
        self.assertFalse(self._rows(other_shortage))
        self.manager.company_ids |= other
        wizard = self.env["l10n_ma.stock.vat.shortage.wizard"].with_user(self.manager).with_context(
            allowed_company_ids=(self.company | other).ids,
        ).create({
            "company_id": other.id, "date_from": date(2026, 5, 1), "date_to": date(2026, 5, 31),
            "journal_id": self.env["account.journal"].search(
                [("company_id", "=", other.id), ("type", "=", "general")], limit=1).id,
        })
        with self.assertRaises(UserError):
            wizard.action_l10n_ma_prepare()

    def test_rights(self):
        """Invariant 5 and 6: the accountant reads the rows, does not run the assistant and writes
        no row; the accounting manager runs it and writes no row by hand either. A shortage of 50 in
        FIFO: 40 untaxed units, then 10 at 5.00 (review finding 4: 10 units gave 0)."""
        product = self._product("Thon droits", self.fifo)
        self._stock(product)
        shortage = self._move(product, 50, self._stock_location(), self.loss, at="2026-05-10 10:00:00")
        self._run(date(2026, 5, 1), date(2026, 5, 31))

        rows = self.env[SHORTAGE].with_user(self.accountant).search([("shortage_move_id", "=", shortage.id)])
        self.assertEqual(sum(rows.mapped("amount")), 50.0)
        with self.assertRaises(AccessError):
            rows.write({"amount": 0.0})
        with self.assertRaises(AccessError):
            self._run(date(2026, 5, 1), date(2026, 5, 31), user=self.accountant)
        with self.assertRaises(AccessError):
            rows.with_user(self.manager).unlink()
        with self.assertRaises(AccessError):
            self.env[SHORTAGE].with_user(self.manager).create({
                "company_id": self.company.id, "shortage_move_id": shortage.id,
            })

    def _report(self, move):
        """A destruction report in the scrap's « Procès-verbal de destruction »."""
        move.l10n_ma_destruction_report_ids = [Command.create({
            "name": "pv-destruction.pdf", "raw": b"%PDF-1.4", "res_model": "stock.move", "res_id": move.id,
        })]
