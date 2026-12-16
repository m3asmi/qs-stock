from contextlib import nullcontext

from freezegun import freeze_time

from odoo import Command
from odoo.tests import TransactionCase, new_test_user


class StockMaCommon(TransactionCase):
    """A company on the `ma` chart created blank (its chart loaded before any move), and the
    helpers of the suites: moves done at a chosen instant, categories, accounts by template id."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.main_company = cls.env.company
        cls.company = cls._ma_company("Société vierge")
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.company.ids))
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.customer_loc = cls.env.ref("stock.stock_location_customers")
        cls.vendor = cls.env["res.partner"].create({"name": "Fournisseur"})

    @classmethod
    def _ma_company(cls, name, load_chart=True):
        company = cls.env["res.company"].create({
            "name": name,
            "country_id": cls.env.ref("base.ma").id,
            "currency_id": cls.env.ref("base.MAD").id,
        })
        cls.env.user.company_ids |= company
        if load_chart:
            cls._load_ma_chart(company)
        return company

    @classmethod
    def _load_ma_chart(cls, company):
        cls.env["account.chart.template"].try_loading("ma", company=company, install_demo=False)

    @classmethod
    def _account(cls, xmlid, company=None):
        return cls.env["account.chart.template"].with_company(company or cls.company).ref(xmlid)

    @classmethod
    def _stock_location(cls, company=None):
        company = company or cls.company
        return cls.env["stock.warehouse"].search([("company_id", "=", company.id)], limit=1).lot_stock_id

    @classmethod
    def _category(cls, name, method="average", account=None, valuation="periodic", company=None):
        vals = {"name": name, "property_cost_method": method, "property_valuation": valuation}
        if account:
            vals["property_stock_valuation_account_id"] = account.id
        return cls.env["product.category"].with_company(company or cls.company).create(vals)

    @classmethod
    def _product(cls, name, category, company=None, **vals):
        return cls.env["product.product"].with_company(company or cls.company).create({
            "name": name, "is_storable": True, "categ_id": category.id, **vals,
        })

    @classmethod
    def _user(cls, login, groups, companies=None):
        companies = companies or cls.company
        return new_test_user(
            cls.env, login=login, groups=groups,
            company_id=companies[0].id, company_ids=[Command.set(companies.ids)],
        )

    @classmethod
    def _move(cls, product, quantity, source, dest, company=None, unit_cost=None, lot=None,
              owner=None, at=None, scrap=False):
        """A move done at `at` (now by default), of one line, valued at `unit_cost` when it
        enters the stock; a scrap (`is_scrap`) with `scrap`."""
        company = company or cls.company
        with freeze_time(at) if at else nullcontext():
            vals = {
                "product_id": product.id,
                "location_id": source.id,
                "location_dest_id": dest.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": quantity,
                "is_scrap": scrap,
            }
            if unit_cost is not None:
                vals.update(value_manual=unit_cost * quantity, price_unit=unit_cost)
            move = cls.env["stock.move"].with_company(company).create(vals)
            move._action_confirm()
            move.move_line_ids.unlink()
            move.move_line_ids = [Command.create({
                "product_id": product.id,
                "location_id": source.id,
                "location_dest_id": dest.id,
                "quantity": quantity,
                "lot_id": lot.id if lot else False,
                "owner_id": owner.id if owner else False,
            })]
            move.picked = True
            move._action_done()
        return move

    @classmethod
    def _receive(cls, product, quantity, unit_cost, company=None, **kwargs):
        dest = kwargs.pop("dest", None) or cls._stock_location(company)
        return cls._move(product, quantity, cls.supplier_loc, dest, company=company,
                         unit_cost=unit_cost, **kwargs)

    @classmethod
    def _deliver(cls, product, quantity, company=None, dest=None, **kwargs):
        source = kwargs.pop("source", None) or cls._stock_location(company)
        return cls._move(product, quantity, source, dest or cls.customer_loc, company=company,
                         **kwargs)

    @classmethod
    def _vat_ready(cls, company=None):
        """The purchase VAT of the `ma` chart active (Community ships most taxes archived), and the
        bank payments of the company booked on the outstanding account, so that a payment
        reconciles its bill and books the cash basis entry of its VAT (account/tests/common.py:
        196-204)."""
        company = company or cls.company
        chart = cls.env["account.chart.template"].with_company(company)
        bank = cls.env["account.journal"].search(
            [("company_id", "=", company.id), ("type", "=", "bank")], limit=1)
        bank.outbound_payment_method_line_ids[:1].payment_account_id = chart.ref(
            "account_journal_payment_credit_account_id")
        taxes = chart.ref("vat_in_20_146") | chart.ref("vat_in_10_150")
        taxes.active = True
        return taxes

    @classmethod
    def _purchase(cls, product, quantity, price_unit, taxes=None, at=None, lot_name=None):
        """A purchase order of one line, confirmed and received in full at `at` (with the lot
        `lot_name`)."""
        order = cls.env["purchase.order"].create({
            "partner_id": cls.vendor.id,
            "order_line": [Command.create({
                "product_id": product.id,
                "product_qty": quantity,
                "uom_id": product.uom_id.id,
                "price_unit": price_unit,
                "tax_ids": [Command.set(taxes.ids if taxes else [])],
            })],
        })
        order.button_confirm()
        with freeze_time(at) if at else nullcontext():
            picking = order.picking_ids
            if lot_name:
                picking.move_ids.move_line_ids.lot_name = lot_name
            picking.move_ids.quantity = quantity
            picking.move_ids.picked = True
            picking.button_validate()
        return order

    @classmethod
    def _bill(cls, order, invoice_date):
        """The vendor bill of `order`, posted on `invoice_date`."""
        bill = cls.env["account.move"].browse(order.action_create_invoice()["res_id"])
        bill.invoice_date = invoice_date
        bill.action_post()
        return bill

    @classmethod
    def _pay(cls, bill, payment_date, amount=None):
        """A bank payment of `bill` on `payment_date`, in full or of `amount`, the rest left open."""
        vals = {
            "payment_date": payment_date,
            "journal_id": cls.env["account.journal"].search(
                [("company_id", "=", bill.company_id.id), ("type", "=", "bank")], limit=1).id,
        }
        if amount is not None:
            vals.update(amount=amount, payment_difference_handling="open")
        return cls.env["account.payment.register"].with_context(
            active_model="account.move", active_ids=bill.ids,
        ).create(vals)._create_payments()

    @classmethod
    def _prorata(cls, value, at, company=None):
        """The deduction prorata `value` (%), entered on `at` on the VAT return ADC080B, the way
        « Valeurs manuelles » does."""
        return cls.env["account.report.external.value"].create({
            "name": "Prorata",
            "value": value,
            "date": at,
            "target_report_expression_id": cls.env.ref(
                "l10n_ma_qs_account_reports.tax_report_vat_adc080b_prorata_pro").id,
            "company_id": (company or cls.company).id,
        })

    @classmethod
    def _count(cls, product, counted, reason, at, location=None):
        """A campaign of the socle (qs_stock_inventory_variance, D-3) counts `counted` units of
        `product` and is applied at `at` with `reason`: returns the move of its variance."""
        location = location or cls._stock_location()
        with freeze_time(at):
            campaign = cls.env["stock.inventory"].create({
                "name": "Comptage",
                "product_selection": "manual",
                "location_ids": [Command.set(location.ids)],
                "product_ids": [Command.set(product.ids)],
            })
            campaign.action_state_to_in_progress()
            quants = campaign.stock_quant_ids.filtered(lambda quant: quant.product_id == product)
            quants.with_context(inventory_mode=True).write(
                {"inventory_quantity": counted, "qs_variance_reason_id": reason.id})
            quants.with_context(inventory_mode=True).action_apply_inventory()
            campaign.action_state_to_done()
        return cls.env["stock.move"].search(
            [("product_id", "=", product.id), ("qs_inventory_variance_id", "!=", False)],
            order="id desc", limit=1)

    @staticmethod
    def _lines(move):
        """{account code: balance} of an entry."""
        result = {}
        for line in move.line_ids:
            code = line.account_id.with_company(move.company_id).code
            result[code] = result.get(code, 0.0) + line.balance
        return result
