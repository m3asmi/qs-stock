from collections import defaultdict
from datetime import datetime, time, timedelta

from odoo import _, models


class ResCompany(models.Model):
    _inherit = "res.company"

    # These methods run on the company as superuser, once the caller's right to it is checked
    # (wizard/stock_closing_wizard.py), and compute for this company only: `total_value` sums the
    # companies of the context (stock_account/models/product.py:188).

    def _l10n_ma_stock_end_of_day(self, date):
        """The instant the inventory of `date` is taken: the end of the day, as the stock closing
        of that date (stock_account/models/res_company.py:70)."""
        return datetime.combine(date, time.max)

    def _l10n_ma_stock_context(self, date):
        return {"allowed_company_ids": self.ids, "to_date": self._l10n_ma_stock_end_of_day(date)}

    def _l10n_ma_stock_quantities(self, date):
        """{(product, lot, location): quantity} held by the company in its valued locations
        (internal and transit ones of its own, stock_account/models/stock_location.py) at the end of
        `date`, rebuilt from the done move lines, never from the current quants. Stock owned by a
        third party is left out, as in the valuation (product.py:311-313)."""
        self.ensure_one()
        locations = self.env["stock.location"].with_context(active_test=False).search(
            [("company_id", "=", self.id), ("usage", "in", ("internal", "transit"))])
        domain = [
            ("company_id", "=", self.id),
            ("state", "=", "done"),
            ("date", "<=", self._l10n_ma_stock_end_of_day(date)),
            ("product_id.is_storable", "=", True),
            ("owner_id", "in", [False, self.partner_id.id]),
        ]
        quantities = defaultdict(float)
        MoveLine = self.env["stock.move.line"]
        for location_field, sign in (("location_dest_id", 1), ("location_id", -1)):
            for product, lot, location, quantity in MoveLine._read_group(
                    domain + [(location_field, "in", locations.ids)],
                    ["product_id", "lot_id", location_field], ["quantity_product_uom:sum"]):
                quantities[product, lot, location] += sign * quantity
        return {key: quantity for key, quantity in quantities.items() if not key[0].uom_id.is_zero(quantity)}

    def _l10n_ma_stock_values(self, quantities, date):
        """{(product, lot): (quantity, value)} at the end of `date`, the lot only for a product
        valued by lot: the value is Odoo's own (`total_value` at that date), the one the stock
        closing books. A lot is read in Odoo's valuation context, as a product reads its lots
        (stock_account/models/product.py:118-139): out of it, a lot counts the warehouses only
        (stock_lot.py:35-36, stock/models/product.py:395-399), not a transit location outside."""
        totals = defaultdict(float)
        for (product, lot, _location), quantity in quantities.items():
            totals[product, lot if product.lot_valuated else lot.browse()] += quantity
        context = self._l10n_ma_stock_context(date)
        result = {}
        for (product, lot), quantity in totals.items():
            record = product.with_company(self).with_context(**context)
            if lot:
                record = lot.with_env(record._with_valuation_context().env)
            result[product, lot] = (quantity, record.total_value)
        return result

    def _l10n_ma_closing_inventory_lines(self, date):
        """The lines of the detailed inventory (CGI art. 145-II) of the company at the end of `date`:
        per account, the stock account of the product's family, the one the stock closing values it
        on (stock_account/models/res_company.py:36-48; a valued location, internal or transit, has
        no account of its own: stock_location_views.xml:11-14); per product, its lot when valued by
        lot, and location: unit, quantity, unit cost and value.
        The value of a product (or lot) is shared among its locations by quantity, the last one
        taking the rounding, so that their sum is the value the closing books. Extended by the
        production for its own stocks (MA-12)."""
        self.ensure_one()
        quantities = self._l10n_ma_stock_quantities(date)
        values = self._l10n_ma_stock_values(quantities, date)
        places = defaultdict(lambda: defaultdict(float))
        for (product, lot, location), quantity in quantities.items():
            places[product, lot if product.lot_valuated else lot.browse()][location] += quantity
        currency = self.currency_id
        lines = []
        for (product, lot), (total_quantity, total_value) in values.items():
            product = product.with_company(self)
            family_account = product.product_tmpl_id._get_product_accounts()["stock_valuation"]
            located = sorted(places[product, lot].items(), key=lambda item: item[0].id)
            left = total_value
            for index, (location, quantity) in enumerate(located):
                if index == len(located) - 1:
                    value = currency.round(left)
                else:
                    value = currency.round(total_value * quantity / total_quantity) if total_quantity else 0.0
                left -= value
                lines.append({
                    "account": family_account,
                    "product": product,
                    "lot": lot,
                    "location": location,
                    "uom": product.uom_id,
                    "quantity": quantity,
                    "unit_cost": value / quantity if quantity else 0.0,
                    "value": value,
                })
        return lines

    def _l10n_ma_stock_ledger(self, accounts, date):
        """{account: balance} of the company's posted entries dated up to `date`."""
        groups = self.env["account.move.line"]._read_group([
            ("company_id", "=", self.id),
            ("parent_state", "=", "posted"),
            ("date", "<=", date),
            ("account_id", "in", accounts.ids),
        ], ["account_id"], ["balance:sum"])
        return dict(groups)

    def _l10n_ma_stock_closing_move(self, date):
        """The company's posted stock closing of `date`, the last one when there are several."""
        self.ensure_one()
        return self.env["account.move"].search([
            ("inventory_closing", "=", True),
            ("state", "=", "posted"),
            ("company_id", "=", self.id),
            ("date", "=", date),
        ], order="closing_datetime desc, id desc", limit=1)

    def _l10n_ma_stock_inventory_name(self, date):
        return "inventaire_detaille_%s_%s.pdf" % (self.id, date.isoformat())

    def _l10n_ma_stock_inventory_attachment(self, closing):
        """The detailed inventory archived on the posted stock closing `closing`, if printed."""
        self.ensure_one()
        # sudo: written by the print only; whether it exists decides, whoever asks.
        return self.env["ir.attachment"].sudo().search([
            ("res_model", "=", "account.move"),
            ("res_id", "=", closing.id),
            ("name", "=", self._l10n_ma_stock_inventory_name(closing.date)),
        ], limit=1)

    def _l10n_ma_stock_stock_accounts(self):
        """The company's accounts of the CGNC stocks (codes 31…), current or former ones."""
        self.ensure_one()
        Account = self.env["account.account"].with_company(self).with_context(active_test=False)
        return Account.search([*Account._check_company_domain(self), ("code", "=like", "31%")])

    # Depreciation candidates (D-5, D7)

    def _l10n_ma_stock_blocked_lots(self, lots, date):
        """Those of `lots` blocked at the end of `date`: their last hold decision up to then
        (qs_lot_hold) led them to `blocked`."""
        decisions = self.env["qs.stock.lot.hold.decision"].search(
            [("lot_id", "in", lots.ids), ("date", "<=", self._l10n_ma_stock_end_of_day(date))],
            order="date desc, id desc")
        last = {}
        for decision in decisions:
            last.setdefault(decision.lot_id, decision)
        return lots.filtered(lambda lot: lot in last and last[lot].state_to == "blocked")

    def _l10n_ma_stock_dormant_products(self, products, date):
        """Those of `products` that neither entered nor left the company's valued stock during the
        dormancy threshold up to the end of `date`; none when the threshold is 0."""
        days = self.l10n_ma_stock_dormant_days
        if not days:
            return products.browse()
        end = self._l10n_ma_stock_end_of_day(date)
        moving = self.env["stock.move"]._read_group([
            ("company_id", "=", self.id),
            ("product_id", "in", products.ids),
            ("state", "=", "done"),
            ("date", ">", end - timedelta(days=days)),
            ("date", "<=", end),
            "|", ("is_in", "=", True), ("is_out", "=", True),
        ], ["product_id"], [])
        return products - products.browse([product.id for product, in moving])

    def _l10n_ma_depreciation_candidates(self, date):
        """Products and lots held at the end of `date` that may need a provision: expired lot, lot
        blocked at that date, product dormant. Quantity and value at cost; the current value and
        the provision are the accountant's (loi 9-88 art. 14-16, CGI art. 10-I-F-2°)."""
        self.ensure_one()
        quantities = self._l10n_ma_stock_quantities(date)
        held = defaultdict(float)
        for (product, lot, _location), quantity in quantities.items():
            held[product, lot] += quantity
        values = self._l10n_ma_stock_values(quantities, date)
        products = self.env["product.product"].union([product for product, _lot in held])
        lots = self.env["stock.lot"].union([lot for _product, lot in held])
        end = self._l10n_ma_stock_end_of_day(date)
        expired = lots.filtered(lambda lot: lot.expiration_date and lot.expiration_date <= end)
        blocked = self._l10n_ma_stock_blocked_lots(lots, date)
        dormant = self._l10n_ma_stock_dormant_products(products, date)
        dormant_reason = _("Article sans entrée ni sortie depuis %s jours", self.l10n_ma_stock_dormant_days)
        lines = []
        for (product, lot), quantity in sorted(held.items(), key=lambda item: (item[0][0].id, item[0][1].id)):
            if product.uom_id.compare(quantity, 0) <= 0:
                continue
            reasons = []
            if lot in expired:
                reasons.append(_("Lot périmé"))
            if lot in blocked:
                reasons.append(_("Lot bloqué"))
            if product in dormant:
                reasons.append(dormant_reason)
            if not reasons:
                continue
            total_quantity, total_value = values[product, lot if product.lot_valuated else lot.browse()]
            value = total_value * quantity / total_quantity if total_quantity else 0.0
            lines.append({
                "product": product,
                "lot": lot,
                "uom": product.uom_id,
                "quantity": quantity,
                "value": self.currency_id.round(value),
                "reasons": " ; ".join(reasons),
            })
        return lines
