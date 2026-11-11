from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta

from markupsafe import Markup

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL
from odoo.tools.misc import format_date

# The deduction prorata of the VAT return ADC080B, a value entered by hand (« Valeurs manuelles »):
# a year without one deducts in full, as the return reads it (l10n_ma_qs_account_reports
# wizard/vat_return_wizard.py:256-257, D6).
PRORATA_EXPRESSION = "l10n_ma_qs_account_reports.tax_report_vat_adc080b_prorata_pro"
FULL_PRORATA = 100.0
ISSUES = [
    ("no_entry", "Aucune entrée"),
    ("no_bill", "Entrée non chiffrée"),
    ("default_prorata", "Prorata par défaut (100 %)"),
]


class L10nMaStockVatShortage(models.Model):
    """The VAT reversed on an unjustified stock shortage (CGI 2026, art. 101-1°, 101-3° and 104-I;
    purchase and logistics specification MA-2 (c), D-3; tasks/FEAT-20-stock-valorise-ma-2.md): one
    row per shortage × entry that covered it × vendor bill line of that entry, with the VAT really
    deducted. Written by the assistant only, as superuser, like the inventory variances of the socle
    (qs_stock_inventory_variance); its rows are the trace of the entry they reverse (D8)."""

    _name = "l10n_ma.stock.vat.shortage"
    _description = "TVA des manquants de stock"
    _order = "date, shortage_move_id, id"

    company_id = fields.Many2one("res.company", string="Société", required=True, readonly=True, index=True)
    currency_id = fields.Many2one(related="company_id.currency_id")
    shortage_move_id = fields.Many2one(
        "stock.move", string="Manquant", required=True, readonly=True, index=True, ondelete="restrict")
    date = fields.Datetime(string="Date du manquant", readonly=True)
    product_id = fields.Many2one("product.product", string="Article", readonly=True)
    lot_id = fields.Many2one("stock.lot", string="Lot", readonly=True)
    reason_id = fields.Many2one(
        "qs.stock.variance.reason", string="Motif", readonly=True, ondelete="restrict",
        help="Motif de l'écart de campagne du manquant, sinon de son transfert.")
    entry_move_id = fields.Many2one(
        "stock.move", string="Entrée", readonly=True, ondelete="restrict",
        help="Entrée en stock qui a couvert le manquant, à la date du manquant.")
    bill_line_id = fields.Many2one(
        "account.move.line", string="Ligne de facture", readonly=True, ondelete="set null",
        help="Ligne de facture fournisseur, ou d'avoir, de la ligne d'achat de l'entrée.")
    quantity = fields.Float(string="Quantité", digits="Product Unit", readonly=True)
    unit_tax = fields.Float(
        string="Taxe déduite par unité", digits="Product Price", readonly=True,
        help="TVA réellement déduite sur la ligne de facture, par unité de l'article : part payée de "
        "chaque taxe sur les paiements, au prorata de l'année de chaque paiement.")
    amount = fields.Monetary(string="Montant reversé", currency_field="currency_id", readonly=True)
    move_id = fields.Many2one(
        "account.move", string="Pièce", readonly=True, index="btree_not_null", ondelete="cascade")
    issue = fields.Selection(ISSUES, string="Signal", readonly=True)

    # The rows record what the assistant computed: only it creates them, in sudo, and nobody but
    # the superuser changes them. Deleting their draft entry deletes them in SQL (ondelete cascade).
    @api.model_create_multi
    def create(self, vals_list):
        self._l10n_ma_check_written_by_assistant()
        return super().create(vals_list)

    def write(self, vals):
        self._l10n_ma_check_written_by_assistant()
        return super().write(vals)

    def unlink(self):
        self._l10n_ma_check_written_by_assistant()
        return super().unlink()

    @api.model
    def _l10n_ma_check_written_by_assistant(self):
        if not self.env.su:
            raise AccessError(_(
                "La TVA des manquants est calculée par l'assistant « TVA des manquants » : ses lignes "
                "ne se créent, ne se modifient ni ne se suppriment à la main."))

    # ------------------------------------------------------------------ shortages (D1, D8)

    @api.model
    def _l10n_ma_shortages(self, company, date_from, date_to):
        """The shortages of the period (invariant 2): done moves of the company from a valued location
        to an inventory one (loss, scrap, campaign variance), of a storable product, by date then id.
        A surplus goes the other way and has no tax effect. The period runs from `date_from` 00:00 to
        the end of `date_to` at the time zone of the company (UTC without one), whoever runs it: the
        VAT period is the company's. The stock closing and the detailed inventory stay at the end of
        the day in UTC, as Odoo's (`_l10n_ma_stock_end_of_day`)."""
        zone = self.with_context(tz=company.tz or "UTC").env.tz

        def start_of(day):
            return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)

        return self.env["stock.move"].with_context(active_test=False).search([
            ("company_id", "=", company.id),
            ("state", "=", "done"),
            ("date", ">=", start_of(date_from)),
            ("date", "<", start_of(date_to + timedelta(days=1))),
            ("location_id.is_valued", "=", True),
            ("location_dest_id.usage", "=", "inventory"),
            ("product_id.is_storable", "=", True),
        ], order="date, id")

    @api.model
    def _l10n_ma_shortage_reason(self, move):
        """The reason of the campaign variance of the move (D-3), otherwise of its transfer."""
        return move.qs_inventory_variance_id.reason_id or move.picking_id.qs_variance_reason_id

    @api.model
    def _l10n_ma_shortage_justified(self, move):
        """D1, D8: the proof is on the taxpayer (CGI 2026, art. 101-1°). A scrap is justified by at
        least one document in its destruction report, read now; another shortage by the reason of
        its campaign variance, otherwise of its transfer. Without a reason, it is not."""
        if move.is_scrap:
            return bool(move.l10n_ma_destruction_report_ids)
        return self._l10n_ma_shortage_reason(move).justifies_shortage

    @api.model
    def _l10n_ma_shortage_quantities(self, move):
        """{lot: quantity in the product unit} the shortage took from the valued stock of the company,
        the stock of a third party left out as in the valuation (stock_account stock_move.py:663);
        an empty lot for a product not tracked by lot."""
        tracked = move.product_id.tracking in ("lot", "serial")
        quantities = defaultdict(float)
        for line in move._get_out_move_lines():
            quantities[line.lot_id if tracked else self.env["stock.lot"]] += line.quantity_product_uom
        return quantities

    # ------------------------------------------------------------------ tracing (D3)

    @api.model
    def _l10n_ma_shortage_trace(self, move, lot, quantity, used):
        """[(entry, quantity)] covering `quantity` of the shortage `move` (of `lot`), at its date minus
        one second, in the stock of the company only (the env's); a part not covered goes without
        entry. Tracked by lot: the entries of the lot, oldest first; otherwise the FIFO stack of Odoo,
        oldest first, or at average cost each entry of the stack by its remaining quantity.
        `used` ({(product, lot, date): {entry: quantity}}) carries what the shortages of the same
        instant already took: the stock at their date does not see them."""
        product = move.product_id
        uom = product.uom_id
        taken = used[(product, lot, move.date)]
        available = []
        for entry, remaining in self._l10n_ma_shortage_stack(product, lot, move.date - timedelta(seconds=1)):
            remaining -= taken[entry]
            if uom.compare(remaining, 0) > 0:
                available.append((entry, remaining))
        if not lot and product.cost_method == "average":
            traced = self._l10n_ma_shares(available, quantity, uom)
        else:
            traced = self._l10n_ma_oldest_first(available, quantity, uom)
        for entry, traced_quantity in traced:
            if entry:
                taken[entry] += traced_quantity
        return traced

    @api.model
    def _l10n_ma_shortage_stack(self, product, lot, at):
        """[(entry, remaining quantity)] of the stock of the product (of the lot) at `at`, oldest
        first: the FIFO stack of Odoo, whose first entry keeps its remaining part only
        (stock_account/models/product.py:660-719); for a lot, its own entries, since the stack of
        Odoo takes the current quantity of the lot (:672)."""
        if lot:
            return self._l10n_ma_lot_stack(product, lot, at)
        stack, first_remaining = product._get_fifo_stack(at_date=at)
        return [(entry, first_remaining if index == 0 else entry._get_valued_qty())
                for index, entry in enumerate(stack)]

    @api.model
    def _l10n_ma_lot_stack(self, product, lot, at):
        """[(entry, remaining quantity)] of `lot` at `at`, oldest first: its valued quantity, rebuilt
        from the done moves of the lot, covered by its latest entries."""
        moves = self.env["stock.move"].search([
            ("product_id", "=", product.id),
            ("company_id", "in", self.env.companies.ids),
            ("state", "=", "done"),
            ("date", "<=", at),
            ("move_line_ids.lot_id", "=", lot.id),
            "|", ("is_in", "=", True), ("is_out", "=", True),
        ], order="date desc, id desc")
        entries = moves.filtered("is_in")
        size = sum(entry._get_valued_qty(lot) for entry in entries) \
            - sum(out._get_valued_qty(lot) for out in moves - entries)
        stack = []
        for entry in entries:
            if product.uom_id.compare(size, 0) <= 0:
                break
            remaining = min(entry._get_valued_qty(lot), size)
            stack.append((entry, remaining))
            size -= remaining
        return stack[::-1]

    @api.model
    def _l10n_ma_oldest_first(self, available, quantity, uom):
        traced, rest = [], quantity
        for entry, remaining in available:
            if uom.compare(rest, 0) <= 0:
                break
            take = min(remaining, rest)
            traced.append((entry, take))
            rest -= take
        if uom.compare(rest, 0) > 0:
            traced.append((self.env["stock.move"], rest))
        return traced

    @api.model
    def _l10n_ma_shares(self, available, quantity, uom):
        """Average cost (D3): each entry by its remaining quantity. The shares are counted in units of
        the « Product Unit » precision, with integers: each entry gets the floor of its exact share,
        and the units left go one each to the largest remainders, oldest entry first on a tie
        (largest remainder method). So no share is below 0 or above its entry's remaining quantity,
        and the shares add up to `quantity` exactly."""
        total = sum(remaining for _entry, remaining in available)
        if uom.compare(total, quantity) <= 0:
            traced = list(available)
            if uom.compare(quantity, total) > 0:
                traced.append((self.env["stock.move"], quantity - total))
            return traced
        scale = 10 ** self.env["decimal.precision"].precision_get("Product Unit")
        wanted = round(quantity * scale)
        units = [round(remaining * scale) for _entry, remaining in available]
        size = sum(units)
        shares = [(wanted * unit) // size for unit in units]
        left = wanted - sum(shares)
        by_remainder = sorted(range(len(units)), key=lambda index: (-((wanted * units[index]) % size), index))
        for index in by_remainder[:left]:
            shares[index] += 1
        return [(entry, share / scale) for (entry, _remaining), share in zip(available, shares, strict=True)
                if share]

    # ------------------------------------------------------------------ amount (D2, D6)

    @api.model
    def _l10n_ma_shortage_entry_tax(self, entry, quantity, date_to, used=None):
        """[{bill_line, quantity, unit_tax, amount, issue}]: the VAT really deducted, up to `date_to`,
        on `quantity` units of the entry `entry` (D2); the quantities add up to `quantity`. A purchased
        entry reads the posted vendor bill lines of its purchase line dated up to `date_to`, credit
        notes deducted: by unit, Σ deducted / Σ quantities billed in the product unit, times
        `quantity`, rounded in the currency, each line by its own share. Another entry (surplus,
        return) stays at 0, flagged; l10n_ma_qs_mrp_accounting extends this hook to manufactured
        entries (tasks/FEAT-20-stock-valorise-ma-2b.md), whose components share `used`, what the
        run already traced (`_l10n_ma_shortage_trace`)."""
        product = entry.product_id
        bills = []
        for line in entry.purchase_line_id.invoice_lines.filtered(
                lambda line: line.parent_state == "posted"
                and line.move_id.move_type in ("in_invoice", "in_refund")
                and line.move_id.date <= date_to):
            sign = -1 if line.move_id.move_type == "in_refund" else 1
            billed = sign * (line.product_uom_id or product.uom_id)._compute_quantity(line.quantity, product.uom_id)
            deducted, default = self._l10n_ma_bill_line_deducted(line, date_to)
            bills.append((line, billed, deducted, default))
        billed_total = sum(billed for _line, billed, _deducted, _default in bills)
        if product.uom_id.is_zero(billed_total):
            return [{"bill_line": self.env["account.move.line"], "quantity": quantity, "unit_tax": 0.0,
                     "amount": 0.0, "issue": "no_bill"}]
        currency = entry.company_id.currency_id
        rest = currency.round(quantity * sum(deducted for _line, _billed, deducted, _default in bills) / billed_total)
        rows = []
        for index, (line, billed, deducted, default) in enumerate(bills):
            amount = rest if index == len(bills) - 1 else currency.round(quantity * deducted / billed_total)
            rest -= amount
            rows.append({
                "bill_line": line,
                "quantity": quantity * billed / billed_total,
                "unit_tax": deducted / billed if billed else 0.0,
                "amount": amount,
                "issue": "default_prorata" if default else False,
            })
        return rows

    @api.model
    def _l10n_ma_bill_line_deducted(self, line, date_to):
        """(VAT deducted on the bill line `line` up to `date_to`, a default prorata read). For each tax,
        the share of the line, by the bases, of the tax lines of its bill whose repartition goes to
        the tax closing; a tax due on payment is deducted at each cash basis entry of the bill dated up
        to `date_to`, for its share of that tax, at the prorata of the year of that entry; another
        tax in full at the date of the bill, at the prorata of its year (D2, D6)."""
        bill = line.move_id
        currency = bill.company_id.currency_id
        deducted, default = 0.0, False
        for tax in line.tax_ids.flatten_taxes_hierarchy():
            tax_amount = self._l10n_ma_tax_balance(bill, tax)
            base = sum(bill.invoice_line_ids.filtered(
                lambda base_line, tax=tax: tax in base_line.tax_ids.flatten_taxes_hierarchy()).mapped("balance"))
            if currency.is_zero(tax_amount) or currency.is_zero(base):
                continue
            share = tax_amount * line.balance / base
            if tax.tax_exigibility == "on_payment" and not bill.always_tax_exigible:
                for caba in bill.tax_cash_basis_created_move_ids.filtered(
                        lambda move: move.state == "posted" and move.date <= date_to):
                    paid = self._l10n_ma_tax_balance(caba, tax)
                    if currency.is_zero(paid):
                        continue
                    prorata, missing = self._l10n_ma_prorata(bill.company_id, caba.date.year)
                    deducted += share * paid / tax_amount * prorata / 100
                    default = default or missing
            else:
                prorata, missing = self._l10n_ma_prorata(bill.company_id, bill.date.year)
                deducted += share * prorata / 100
                default = default or missing
        return deducted, default

    @api.model
    def _l10n_ma_tax_balance(self, move, tax):
        """The balance of the tax lines of `tax` in `move` that go to the tax closing."""
        return sum(move.line_ids.filtered(
            lambda line: line.tax_line_id == tax and line.tax_repartition_line_id.use_in_tax_closing,
        ).mapped("balance"))

    @api.model
    def _l10n_ma_prorata(self, company, year):
        """(deduction prorata of `year`, missing): the latest value of the company dated in the year on
        the prorata line of the VAT return; without one, 100 %, as the return (D6)."""
        value = self.env["account.report.external.value"].search([
            ("target_report_expression_id", "=", self.env.ref(PRORATA_EXPRESSION).id),
            ("company_id", "=", company.id),
            ("date", ">=", date(year, 1, 1)),
            ("date", "<=", date(year, 12, 31)),
        ], order="date desc, id desc", limit=1)
        if not value:
            return FULL_PRORATA, True
        return value.value, False

    # ------------------------------------------------------------------ booking (D4, D5)

    @api.model
    def _l10n_ma_book(self, company, date_from, date_to, journal):
        """(rows created, draft entry) for the shortages of the period without a row tied to an entry
        that is not cancelled: the rows of a cancelled entry, or left without entry, are replaced.
        Runs as superuser for `company` only (wizard/stock_vat_shortage_wizard.py), one run at a
        time per company (`_l10n_ma_lock_company`)."""
        self._l10n_ma_lock_company(company)
        shortages = self._l10n_ma_shortages(company, date_from, date_to)
        existing = self.search([("shortage_move_id", "in", shortages.ids)])
        booked = existing.filtered(lambda row: row.move_id and row.move_id.state != "cancel").shortage_move_id
        existing.filtered(lambda row: row.shortage_move_id not in booked).unlink()
        used = defaultdict(lambda: defaultdict(float))
        vals_list = []
        for move in shortages:
            # Every shortage takes its part of the stock, booked or justified too: those of the same
            # instant do not take it again.
            skip = move in booked or self._l10n_ma_shortage_justified(move)
            reason = self._l10n_ma_shortage_reason(move)
            for lot, quantity in self._l10n_ma_shortage_quantities(move).items():
                for entry, traced in self._l10n_ma_shortage_trace(move, lot, quantity, used):
                    if skip:
                        continue
                    for row in self._l10n_ma_shortage_rows(entry, traced, date_to, used):
                        vals_list.append({
                            "company_id": company.id,
                            "shortage_move_id": move.id,
                            "date": move.date,
                            "product_id": move.product_id.id,
                            "lot_id": lot.id,
                            "reason_id": reason.id,
                            "entry_move_id": entry.id,
                            "bill_line_id": row["bill_line"].id,
                            "quantity": row["quantity"],
                            "unit_tax": row["unit_tax"],
                            "amount": row["amount"],
                            "issue": row["issue"],
                        })
        rows = self.create(vals_list)
        entry = self._l10n_ma_shortage_entry(company, date_from, date_to, journal, rows)
        if entry:
            rows.move_id = entry
        return rows, entry

    @api.model
    def _l10n_ma_lock_company(self, company):
        """Serialize the runs of a company before reading what is booked, so that two runs never
        book the same shortage. The company row is locked without waiting (`try_lock_for_update`,
        odoo/orm/models.py:5090, FOR NO KEY UPDATE SKIP LOCKED): a run in progress makes the second
        one stop at once. Then the row is rewritten unchanged: under REPEATABLE READ, a run whose
        snapshot predates the commit of another run then fails to lock it with a serialization error
        (odoo/sql_db.py:89), and Odoo replays the request (odoo/http/retrying.py:27), which then
        reads the rows the other run booked."""
        if not company.try_lock_for_update(allow_referencing=True):
            raise UserError(_(
                "La TVA des manquants de la société %s est en cours de calcul par un autre utilisateur : "
                "réessayez dans un instant.", company.display_name))
        self.env.cr.execute(SQL("UPDATE res_company SET write_date = write_date WHERE id = %s", company.id))

    @api.model
    def _l10n_ma_shortage_rows(self, entry, quantity, date_to, used=None):
        if not entry:
            return [{"bill_line": self.env["account.move.line"], "quantity": quantity, "unit_tax": 0.0,
                     "amount": 0.0, "issue": "no_entry"}]
        return self._l10n_ma_shortage_entry_tax(entry, quantity, date_to, used)

    @api.model
    def _l10n_ma_shortage_entry(self, company, date_from, date_to, journal, rows):
        """The draft entry dated at the end of the period, validated by the accountant (D5): debit of
        the expense account of the category of each bill line's product, the purchase that bore the
        VAT (D-3, DB1 of tasks/FEAT-20-stock-valorise-ma-2b.md: a material for a manufactured
        product), one line per account, credit of 4455 (D4). None when nothing is to reverse."""
        currency = company.currency_id
        by_account = defaultdict(float)
        for row in rows.filtered(lambda row: not currency.is_zero(row.amount)):
            product = row.bill_line_id.product_id or row.product_id
            by_account[self._l10n_ma_expense_account(company, product)] += row.amount
        if not by_account:
            return self.env["account.move"]
        vat = self.env["account.chart.template"].with_company(company).ref("pcg_4455", raise_if_not_found=False)
        if not vat:
            raise UserError(_(
                "Le compte 4455 (État - TVA facturée) n'existe pas dans le plan de la société %s : "
                "rétablissez-le avant de reverser la TVA des manquants.", company.display_name))
        label = _("TVA reversée sur manquants du %(start)s au %(end)s",
                  start=format_date(self.env, date_from), end=format_date(self.env, date_to))
        lines = []
        for account, amount in by_account.items():
            amount = currency.round(amount)
            lines.append(Command.create({
                "account_id": account.id, "name": label,
                "debit": max(amount, 0.0), "credit": max(-amount, 0.0),
            }))
        total = currency.round(sum(by_account.values()))
        lines.append(Command.create({
            "account_id": vat.id, "name": label, "debit": max(-total, 0.0), "credit": max(total, 0.0),
        }))
        return self.env["account.move"].create({
            "move_type": "entry",
            "journal_id": journal.id,
            "date": date_to,
            "ref": label,
            "narration": self._l10n_ma_shortage_note(rows, date_from, date_to),
            "line_ids": lines,
        })

    @api.model
    def _l10n_ma_expense_account(self, company, product):
        """The purchase account of the product's category (6111, 6121x), up its parents, otherwise the
        company's (account/models/product.py:150)."""
        account = product.product_tmpl_id.with_company(company)._get_category_account(
            "property_account_expense_categ_id", "expense_account_id")
        if not account:
            raise UserError(_(
                "La catégorie de l'article %s n'a pas de compte de charge, ni la société : renseignez-le "
                "avant de reverser la TVA des manquants.", product.display_name))
        return account

    @api.model
    def _l10n_ma_shortage_note(self, rows, date_from, date_to):
        """The note of the entry: line 120 of the return by hand (A-11), the default prorata, the
        entries not priced."""
        notes = [_(
            "Régularisation de la TVA déduite sur les manquants non justifiés du %(start)s au %(end)s "
            "(CGI, art. 101-1°) : portez-la à la main en ligne 120 de la déclaration de la période.",
            start=format_date(self.env, date_from), end=format_date(self.env, date_to))]
        if any(row.issue == "default_prorata" for row in rows):
            notes.append(_(
                "Prorata de déduction absent pour au moins une année : déduction entière appliquée, "
                "comme la déclaration."))
        unpriced = rows.filtered(lambda row: row.issue in ("no_entry", "no_bill"))
        if unpriced:
            notes.append(_(
                "Entrées non chiffrées : %s ligne(s) sans entrée retrouvée ou sans facture d'achat, "
                "comptées à 0 : vérifiez-les.", len(unpriced)))
        return Markup().join(Markup("<p>%s</p>") % note for note in notes)
