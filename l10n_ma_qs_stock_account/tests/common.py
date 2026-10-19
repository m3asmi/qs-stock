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
              owner=None, at=None):
        """A move done at `at` (now by default), of one line, valued at `unit_cost` when it
        enters the stock."""
        company = company or cls.company
        with freeze_time(at) if at else nullcontext():
            vals = {
                "product_id": product.id,
                "location_id": source.id,
                "location_dest_id": dest.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": quantity,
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

    @staticmethod
    def _lines(move):
        """{account code: balance} of an entry."""
        result = {}
        for line in move.line_ids:
            code = line.account_id.with_company(move.company_id).code
            result[code] = result.get(code, 0.0) + line.balance
        return result
