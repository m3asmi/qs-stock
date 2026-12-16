from datetime import datetime, time, timedelta

from freezegun import freeze_time

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.l10n_ma_qs_stock_account.wizard.stock_closing_wizard import INVENTORY_REPORT

from .common import StockMaCommon


@tagged("post_install", "-at_install")
class TestClosingInventory(StockMaCommon):
    """SAA-5.3 (cost methods), MA-7 (closing on the CGNC accounts, detailed inventory of CGI
    145-II), MA-12 (lines extended by the production), D-5 (depreciation candidates), D6 and
    D-10 (inventory differences in perpetual valuation)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.context_today(cls.env.user)
        cls.goods = cls._category("Marchandises", account=cls._account("pcg_3111"))
        cls.raw = cls._category("Matières premières", account=cls._account("pcg_31211"))
        cls.stock = cls._stock_location()
        cls.accountant = cls._user("ma_closing_accountant", "account.group_account_user")

    def _wizard(self, date=None, company=None, user=None, companies=None):
        company = company or self.company
        env = self.env(context=dict(self.env.context, allowed_company_ids=(companies or company).ids))
        wizard = env["l10n_ma.stock.closing.wizard"]
        if user:
            wizard = wizard.with_user(user)
        return wizard.create({"company_id": company.id, "date": date or self.today})

    def _close(self, date=None):
        action = self.company.action_close_stock_valuation(at_date=date or self.today, auto_post=True)
        return self.env["account.move"].browse(action["res_id"])

    @staticmethod
    def _by_product(data):
        result = {}
        for group in data["groups"]:
            for line in group["lines"]:
                values = result.setdefault(line["product"], {"quantity": 0.0, "value": 0.0})
                values["quantity"] += line["quantity"]
                values["value"] += line["value"]
        return result

    # SAA-5.3

    def test_saa_5_3_average_and_fifo(self):
        average = self._product("CMUP", self.goods)
        fifo = self._product("FIFO", self._category("Marchandises FIFO", method="fifo",
                                                    account=self._account("pcg_3111")))
        for product in (average, fifo):
            self._receive(product, 100, 10)
            self._receive(product, 100, 12)
            self._deliver(product, 50)
        lines = self._by_product(self._wizard()._l10n_ma_inventory_data())
        self.assertAlmostEqual(lines[average]["value"], 1650)
        self.assertAlmostEqual(lines[average]["value"] / lines[average]["quantity"], 11)
        self.assertAlmostEqual(lines[fifo]["value"], 1700)

    # The screen of Odoo and its menu

    def test_accountant_closes_from_odoo_screen(self):
        """The two calls of the screen (account/static/src/components/stock_valuation/controller.js),
        as a plain accountant: no Inventory group, no administration."""
        self.assertFalse(self.accountant.has_group("stock.group_stock_user"))
        self.assertFalse(self.accountant.has_group("account.group_account_manager"))
        self._receive(self._product("Négoce", self.goods), 1200, 100)
        env = self.env(user=self.accountant, context={"allowed_company_ids": self.company.ids})
        report = env["account.stock.valuation.report"].get_report_values(date=str(self.today))
        self.assertTrue(report["data"]["ending_stock"])
        action = env["res.company"].browse(self.company.id).action_close_stock_valuation(
            include_accruals=True, auto_post=True,
        )
        move = self.env["account.move"].browse(action["res_id"])
        self.assertEqual(move.state, "posted")
        self.assertEqual(self._lines(move), {"311100": 120000.0, "611400": -120000.0})

    def test_closing_menu(self):
        menu = self.env.ref("l10n_ma_qs_stock_account.menu_l10n_ma_stock_valuation_closing")
        self.assertEqual(menu.action, self.env.ref("account.action_report_stock_valuation"))
        self.assertEqual(menu.parent_id, self.env.ref("account.account_closing_menu"))
        for login, group, visible in (
            ("ma_menu_accountant", "account.group_account_user", True),
            ("ma_menu_manager", "account.group_account_manager", True),
            ("ma_menu_invoicing", "account.group_account_invoice", False),
            ("ma_menu_readonly", "account.group_account_readonly", False),
        ):
            with self.subTest(group=group):
                menus = self.env["ir.ui.menu"].with_user(self._user(login, group))._visible_menu_ids()
                self.assertEqual(menu.id in menus, visible)

    # MA-7

    def test_ma7_goods_closings_on_3111_and_6114(self):
        product = self._product("Négoce", self.goods)
        self._receive(product, 1200, 100)
        first = self._close()
        self.assertEqual(self._lines(first), {"311100": 120000.0, "611400": -120000.0})
        self._receive(product, 300, 100)
        second = self._close()
        self.assertEqual(self._lines(second), {"311100": 30000.0, "611400": -30000.0})

    def test_ma7_components_sent_to_production(self):
        product = self._product("Composant", self.raw)
        self._receive(product, 10, 100)
        self.assertEqual(self._lines(self._close()), {"312110": 1000.0, "612410": -1000.0})
        production = product.with_company(self.company).property_stock_production
        self._deliver(product, 6, dest=production)
        # the 600 DH of components already sent to the production go to 61241 once
        self.assertEqual(self._lines(self._close()), {"312110": -600.0, "612410": 600.0})
        data = self._wizard()._l10n_ma_inventory_data()
        self.assertEqual([(g["account"], g["value"]) for g in data["groups"]],
                         [(self._account("pcg_31211"), 400.0)])

    def test_ma7_closing_of_a_prior_fiscal_year(self):
        # the variation stays on 6114 across fiscal years: Odoo's continental move would read the
        # balance at the start of the current year and every earlier variation (company.py:1535-1556)
        year_end = self.today.replace(year=self.today.year - 1, month=12, day=31)
        product = self._product("Négoce N-1", self.goods)
        self._receive(product, 1200, 100, at=datetime.combine(year_end, time(12)) - timedelta(days=16))
        self.assertEqual(self._lines(self._close(year_end)), {"311100": 120000.0, "611400": -120000.0})
        self._receive(product, 300, 100)
        self.assertEqual(self._lines(self._close()), {"311100": 30000.0, "611400": -30000.0})
        self._deliver(product, 500)
        self.assertEqual(self._lines(self._close()), {"311100": -50000.0, "611400": 50000.0})

    def test_ma7_accounts_shared_between_families(self):
        # two families on 3111 and one on 3112, all three on the variation account 6114
        other_goods = self._category("Marchandises bis", account=self._account("pcg_3111"))
        group_b = self._category("Marchandises B", account=self._account("pcg_3112"))
        first, second, third = (self._product(name, category) for name, category in (
            ("Négoce A", self.goods), ("Négoce A bis", other_goods), ("Négoce B", group_b)))
        self._receive(first, 10, 100)
        self._receive(second, 5, 100)
        self._receive(third, 4, 100)
        self.assertEqual(self._lines(self._close()), {"311100": 1500.0, "311200": 400.0, "611400": -1900.0})
        self._receive(first, 10, 100)
        self._receive(third, 1, 100)
        self.assertEqual(self._lines(self._close()), {"311100": 1000.0, "311200": 100.0, "611400": -1100.0})

    def test_empty_perpetual_family_keeps_6114(self):
        # invariant 5 reads the products: a family in perpetual without goods changes nothing
        self._category("Permanent vide", valuation="real_time", account=self._account("pcg_3112"))
        self.assertTrue(self.company._l10n_ma_stock_periodic_only())
        product = self._product("Négoce seul", self.goods)
        self._receive(product, 1200, 100)
        self._close()
        self._receive(product, 300, 100)
        self.assertEqual(self._lines(self._close()), {"311100": 30000.0, "611400": -30000.0})

    def test_mixed_company_keeps_odoo_closing(self):
        # out of this task (invariant 5): a product in perpetual, and Odoo's continental move stays
        perpetual = self._category("Permanent", valuation="real_time", account=self._account("pcg_3112"))
        self._product("Article permanent", perpetual)
        self.assertFalse(self.company._l10n_ma_stock_periodic_only())
        product = self._product("Négoce mixte", self.goods)
        self._receive(product, 1200, 100)
        self.assertEqual(self._lines(self._close()), {"311100": 120000.0, "611400": -120000.0})
        self._receive(product, 300, 100)
        self.assertEqual(self._lines(self._close()),
                         {"311100": 30000.0, "611400": 0.0, "611100": -30000.0})

    def test_company_default_in_perpetual_is_mixed(self):
        # a default in perpetual without goods changes nothing; a good of a family without a
        # valuation of its own follows it, archived as well
        self.company.inventory_valuation = "real_time"
        self.assertTrue(self.company._l10n_ma_stock_periodic_only())
        family = self._category("Sans valorisation propre", valuation=False)
        product = self._product("Article au défaut", family)
        product.action_archive()
        self.assertFalse(self.company._l10n_ma_stock_periodic_only())
        family.with_company(self.company).property_valuation = "periodic"
        self.assertTrue(self.company._l10n_ma_stock_periodic_only())

    def test_third_party_excluded_and_chosen_company_only(self):
        product = self.env["product.product"].create({
            "name": "Article partagé", "is_storable": True, "categ_id": self.goods.id,
        })
        self._receive(product, 10, 10)
        self._receive(product, 5, 10, owner=self.vendor)
        self._receive(product, 7, 30, company=self.main_company)
        data = self._wizard(companies=self.company | self.main_company)._l10n_ma_inventory_data()
        self.assertEqual(self._by_product(data), {product: {"quantity": 10.0, "value": 100.0}})

    def test_inventory_rebuilt_at_date_from_moves(self):
        product = self._product("Historique", self.goods)
        now = datetime.combine(self.today, time(12))
        shelf = self.env["stock.location"].create({"name": "Étagère", "location_id": self.stock.id})
        transit = self.env["stock.location"].create({
            "name": "En route", "location_id": self.stock.id,
            "valuation_account_id": self._account("pcg_3116").id,
        })
        self._receive(product, 10, 10, at=now - timedelta(days=5))
        self._receive(product, 3, 10, dest=shelf, at=now - timedelta(days=4))
        self._receive(product, 2, 10, dest=transit, at=now - timedelta(days=4))
        self._deliver(product, 4, at=now - timedelta(days=2))
        data = self._wizard(date=self.today - timedelta(days=3))._l10n_ma_inventory_data()
        self.assertFalse(data["final"])
        rows = sorted((g["account"].code, line["location"].name, line["quantity"], line["value"])
                      for g in data["groups"] for line in g["lines"])
        # an internal location's own account is left aside: the closing values the stock on the
        # family's account (stock_account/models/res_company.py:36-48)
        self.assertEqual(rows, [
            ("311100", "En route", 2.0, 20.0),
            ("311100", "Stock", 10.0, 100.0),
            ("311100", "Étagère", 3.0, 30.0),
        ])

    def test_former_stock_account_keeps_its_gap(self):
        # the family moves from 3111 to 3112: the closing values 3112, 3111 keeps its balance
        product = self._product("Changé de compte", self.goods)
        self._receive(product, 1, 100)
        self._close()
        self.goods.with_company(self.company).property_stock_valuation_account_id = self._account("pcg_3112")
        # the product accounts are cached for the transaction (account/models/product.py:129-133)
        self.env.cr.cache.pop("account_product_accounts", None)
        self._close()
        data = self._wizard(user=self.accountant)._l10n_ma_inventory_data()
        self.assertFalse(data["final"])
        self.assertEqual([(g["account"], g["value"], g["ledger"], g["gap"]) for g in data["groups"]], [
            (self._account("pcg_3111"), 0.0, 100.0, -100.0),
            (self._account("pcg_3112"), 100.0, 100.0, 0.0),
        ])

    def test_internal_location_account_and_gap_keep_it_provisional(self):
        # the review's case: an internal location carrying 3116, a product of the 3111 family
        product = self._product("Rangé à part", self.goods)
        apart = self.env["stock.location"].create({
            "name": "À part", "location_id": self.stock.id, "valuation_account_id": self._account("pcg_3116").id,
        })
        self._receive(product, 1, 10, dest=apart)
        closing = self._close()
        data = self._wizard(user=self.accountant)._l10n_ma_inventory_data()
        self.assertTrue(data["final"])
        self.assertEqual([(g["account"], g["value"], g["gap"]) for g in data["groups"]],
                         [(self._account("pcg_3111"), 10.0, 0.0)])
        # a later entry of the closing day on the stock account: a gap, no definitive inventory
        entry = self.env["account.move"].create({
            "date": self.today,
            "journal_id": closing.journal_id.id,
            "line_ids": [
                Command.create({"account_id": self._account("pcg_3111").id, "debit": 5.0}),
                Command.create({"account_id": self._account("pcg_6114").id, "credit": 5.0}),
            ],
        })
        entry.action_post()
        wizard = self._wizard(user=self.accountant)
        data = wizard._l10n_ma_inventory_data()
        self.assertFalse(data["final"])
        self.assertEqual((data["closing"], data["value"], data["ledger"], data["gap"]), (closing, 10.0, 15.0, -5.0))
        self.assertEqual(wizard.action_print_inventory()["type"], "ir.actions.report")
        self.assertFalse(self.env["ir.attachment"].search_count([("name", "=like", "inventaire_detaille_%")]))

    def test_pdf_attached_to_the_closing_and_reprinted_as_is(self):
        product = self._product("Archivé", self.goods)
        self._receive(product, 8, 25)
        # an accountant, not an administrator: Odoo asks the administrator to set the document
        # layout first (ir_actions_report.py:891)
        provisional = self._wizard(user=self.accountant)
        self.assertFalse(provisional._l10n_ma_inventory_data()["final"])
        self.assertEqual(provisional.action_print_inventory()["type"], "ir.actions.report")
        self.assertFalse(self.env["ir.attachment"].search_count([("name", "=like", "inventaire_detaille_%")]))
        closing = self._close()
        wizard = self._wizard(user=self.accountant)
        data = wizard._l10n_ma_inventory_data()
        self.assertTrue(data["final"])
        self.assertEqual(data["closing"], closing)
        self.assertEqual((data["value"], data["ledger"], data["gap"]), (200.0, 200.0, 0.0))
        # wkhtmltopdf reads the report assets from the server (odoo/tests/common.py:1501)
        with self.allow_pdf_render():
            first = wizard.action_print_inventory()
        attachments = self.env["ir.attachment"].search([
            ("res_model", "=", "account.move"), ("res_id", "=", closing.id)])
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments.mimetype, "application/pdf")
        self.assertIn(f"/web/content/{attachments.id}", first["url"])
        content = attachments.raw.content
        # rendered by the report's own route, an archived inventory is refused, never redone
        with self.assertRaisesRegex(UserError, "réimprimez"):
            self.env["ir.actions.report"].with_user(self.accountant)._render_qweb_html(INVENTORY_REPORT, wizard.ids)
        self._receive(product, 1, 25)
        second = self._wizard(user=self.accountant).action_print_inventory()
        self.assertEqual(second["url"], first["url"])
        self.assertEqual(self.env["ir.attachment"].search_count([
            ("res_model", "=", "account.move"), ("res_id", "=", closing.id)]), 1)
        self.assertEqual(attachments.raw.content, content)

    def test_company_checked_before_anything(self):
        other = self._wizard(company=self.main_company, user=self.accountant, companies=self.company)
        with self.assertRaises(AccessError):
            other._l10n_ma_inventory_data()
        with self.assertRaises(AccessError):
            other.action_print_inventory()
        with self.assertRaises(AccessError):
            other.action_print_candidates()
        base_user = self._user("ma_closing_base", "base.group_user")
        with self.assertRaises(AccessError):
            self._wizard(user=base_user)

    # D6, D-10: inventory differences in perpetual valuation

    def test_perpetual_differences_on_658_and_758(self):
        category = self._category("Permanent", valuation="real_time", account=self._account("pcg_3111"))
        shortage = self._product("Manquant", category)
        surplus = self._product("Excédent", category)
        native = self._product("Excédent natif", category)
        loss_location = shortage.with_company(self.company).property_stock_inventory
        loss_location.valuation_account_id = self._account("pcg_6588")
        for product in (shortage, surplus, native):
            self._receive(product, 10, 10)

        def count(product, quantity):
            quant = self.env["stock.quant"].search([
                ("product_id", "=", product.id), ("location_id", "=", self.stock.id)])
            quant.with_context(inventory_mode=True).inventory_quantity = quantity
            quant._apply_inventory()
            move = self.env["stock.move"].search([
                ("product_id", "=", product.id), ("is_inventory", "=", True)], order="id desc", limit=1)
            return self._lines(move.account_move_id)

        # without the setting: Odoo's own behaviour, the surplus on the location's account
        self.assertEqual(count(native, 13), {"311100": 30.0, "658800": -30.0})
        self.company.l10n_ma_inventory_gain_account_id = self._account("pcg_7588")
        self.assertEqual(count(shortage, 0), {"311100": -100.0, "658800": 100.0})
        self.assertEqual(count(surplus, 14), {"311100": 40.0, "758800": -40.0})

    def test_surplus_account_for_ma_companies_only(self):
        main = self.main_company
        env = self.env(context=dict(self.env.context, allowed_company_ids=main.ids))
        Account = env["account.account"]
        loss, gain = (Account.search([("account_type", "=", kind), *Account._check_company_domain(main)], limit=1)
                      for kind in ("expense", "income_other"))
        category = env["product.category"].create({
            "name": "Permanent hors Maroc", "property_valuation": "real_time", "property_cost_method": "average",
        })
        product = env["product.product"].create({"name": "Excédent hors Maroc", "is_storable": True,
                                                 "categ_id": category.id})
        product.with_company(main).property_stock_inventory.valuation_account_id = loss
        main.l10n_ma_inventory_gain_account_id = gain
        self._receive(product, 10, 10, company=main)
        quant = env["stock.quant"].search([
            ("product_id", "=", product.id), ("location_id", "=", self._stock_location(main).id)])
        quant.with_context(inventory_mode=True).inventory_quantity = 13
        quant._apply_inventory()
        move = env["stock.move"].search([("product_id", "=", product.id), ("is_inventory", "=", True)])
        self.assertIn(loss, move.account_move_id.line_ids.account_id)
        self.assertNotIn(gain, move.account_move_id.line_ids.account_id)

    # D-5, D7: depreciation candidates

    def test_depreciation_candidates(self):
        day = self.today - timedelta(days=10)
        noon = datetime.combine(day, time(12))
        tracked = self._product("Produit en lots", self.goods, tracking="lot", use_expiration_date=True)
        blocked = self.env["stock.lot"].create({"name": "L-BLOQUE", "product_id": tracked.id})
        expired = self.env["stock.lot"].create({
            "name": "L-PERIME", "product_id": tracked.id, "expiration_date": noon - timedelta(days=1),
        })
        fresh = self.env["stock.lot"].create({
            "name": "L-FRAIS", "product_id": tracked.id, "expiration_date": noon + timedelta(days=30),
        })
        for lot in (blocked, expired, fresh):
            self._receive(tracked, 5, 10, lot=lot, at=noon - timedelta(days=20))
        with freeze_time(noon - timedelta(days=15)):
            blocked._qs_apply_decision("block", "Contrôle qualité")
        with freeze_time(noon + timedelta(days=5)):
            blocked._qs_apply_decision("release", "Contrôle levé")
        self.assertEqual(blocked.qs_hold_state, "available")
        dormant = self._product("Dormant", self.goods)
        self._receive(dormant, 4, 25, at=noon - timedelta(days=200))
        active = self._product("Actif", self.goods)
        self._receive(active, 4, 25, at=noon - timedelta(days=30))

        self.company.l10n_ma_stock_dormant_days = 180
        lines = self._wizard(date=day)._l10n_ma_candidates_data()["lines"]
        found = {(line["product"], line["lot"]): (line["quantity"], line["value"], line["reasons"])
                 for line in lines}
        self.assertEqual(set(found), {(tracked, blocked), (tracked, expired),
                                      (dormant, self.env["stock.lot"])})
        self.assertEqual(found[tracked, blocked][:2], (5.0, 50.0))
        self.assertIn("bloqué", found[tracked, blocked][2])
        self.assertIn("périmé", found[tracked, expired][2])
        self.assertEqual(found[dormant, self.env["stock.lot"]][:2], (4.0, 100.0))
        self.assertIn("180", found[dormant, self.env["stock.lot"]][2])

        # 0 switches dormancy off, and dormancy only
        self.company.l10n_ma_stock_dormant_days = 0
        lines = self._wizard(date=day)._l10n_ma_candidates_data()["lines"]
        self.assertEqual({(line["product"], line["lot"]) for line in lines},
                         {(tracked, blocked), (tracked, expired)})
        candidates = self._wizard(date=day, user=self.accountant)
        self.assertEqual(len(candidates._l10n_ma_candidates_data()["lines"]), 2)
        self.assertEqual(candidates.action_print_candidates()["type"], "ir.actions.report")

    # Follow-ups of the review (tasks/FIX-20-stock-valorise-suites.md)

    def test_lot_in_transit_outside_any_warehouse(self):
        # a lot read in Odoo's valuation context, as the closing reads it: a transit location of the
        # company outside any warehouse is valued too
        product = self._product("Valorisé par lot en transit", self.goods, tracking="lot", lot_valuated=True)
        lot = self.env["stock.lot"].create({"name": "LOT-TRANSIT", "product_id": product.id})
        transit = self.env["stock.location"].create({
            "name": "Transit hors entrepôt", "usage": "transit", "company_id": self.company.id})
        self._receive(product, 10, 10, lot=lot, dest=transit)
        self.assertEqual(self._lines(self._close()), {"311100": 100.0, "611400": -100.0})
        # the inventory is printed in another request: the lot value the closing computed is not
        # in its cache (stock_account/models/stock_lot.py:22 depends on no location)
        self.env.invalidate_all()
        data = self._wizard()._l10n_ma_inventory_data()
        self.assertEqual(self._by_product(data), {product: {"quantity": 10.0, "value": 100.0}})
        self.assertEqual((data["value"], data["ledger"], data["gap"]), (100.0, 100.0, 0.0))
        self.assertTrue(data["final"])

    def test_report_route_archives_a_final_inventory(self):
        yesterday = self.today - timedelta(days=1)
        product = self._product("Rendu par l'adresse", self.goods)
        self._receive(product, 4, 25, at=datetime.combine(yesterday, time(12)))
        closing = self._close(yesterday)
        report = self.env["ir.actions.report"].with_user(self.accountant).with_context(force_report_rendering=True)

        def archived(closing):
            return self.env["ir.attachment"].search([("res_model", "=", "account.move"), ("res_id", "=", closing.id)])

        # /report/pdf/<report>/<id> renders through _render_qweb_pdf (web/controllers/report.py:42-43)
        with self.allow_pdf_render():
            first, kind = report._render_qweb_pdf(INVENTORY_REPORT, self._wizard(yesterday, user=self.accountant).ids)
            self.assertEqual(kind, "pdf")
            attachment = archived(closing)
            self.assertEqual(len(attachment), 1)
            self.assertEqual(attachment.raw.content, first)
            second, _kind = report._render_qweb_pdf(INVENTORY_REPORT, self._wizard(yesterday, user=self.accountant).ids)
            self.assertEqual(second, first)
            self.assertEqual(len(archived(closing)), 1)
            # a gap with the ledger: provisional, archived nowhere
            self._receive(product, 1, 25)
            today_closing = self._close()
            entry = self.env["account.move"].create({
                "date": self.today,
                "journal_id": today_closing.journal_id.id,
                "line_ids": [
                    Command.create({"account_id": self._account("pcg_3111").id, "debit": 5.0}),
                    Command.create({"account_id": self._account("pcg_6114").id, "credit": 5.0}),
                ],
            })
            entry.action_post()
            gap = self._wizard(user=self.accountant)
            _content, kind = report._render_qweb_pdf(INVENTORY_REPORT, gap.ids)
            self.assertEqual(kind, "pdf")
        self.assertFalse(archived(today_closing))
        html, _kind = self.env["ir.actions.report"].with_user(self.accountant)._render_qweb_html(
            INVENTORY_REPORT, gap.ids)
        self.assertIn("provisoire", str(html))

    def test_done_move_keeps_its_date(self):
        # a manufacturing order redates its done component moves at its completion (mrp/models/
        # mrp_production.py:2428-2434): a done move keeps its own date in a company of the `ma` chart
        march_31 = self.today.replace(year=self.today.year - 1, month=3, day=31)
        noon = datetime.combine(march_31, time(12))
        april_10 = datetime.combine(march_31.replace(month=4, day=10), time(12))
        product = self._product("Composant d'un OF", self.raw)
        self._receive(product, 10, 100, at=noon - timedelta(days=10))
        production = product.with_company(self.company).property_stock_production
        component = self._deliver(product, 6, dest=production, at=noon)
        closing = self._close(march_31)
        self.assertEqual(self._lines(closing), {"312110": 400.0, "612410": -400.0})
        component.date = april_10
        self.assertEqual(component.date, noon)
        self.assertEqual(component.move_line_ids.date, noon)
        data = self._wizard(date=march_31)._l10n_ma_inventory_data()
        self.assertEqual(self._by_product(data), {product: {"quantity": 4.0, "value": 400.0}})
        self.assertEqual((data["closing"], data["gap"]), (closing, 0.0))
        self.assertTrue(data["final"])
        # an earlier date is applied: Odoo's backdated inventory (stock/models/stock_quant.py:1058-1061)
        component.date = noon - timedelta(days=1)
        self.assertEqual(component.date, noon - timedelta(days=1))
        # outside the `ma` chart: redated as Odoo does
        main = self.main_company
        env = self.env(context=dict(self.env.context, allowed_company_ids=main.ids))
        category = env["product.category"].create({"name": "Composants hors Maroc", "property_cost_method": "average"})
        other = env["product.product"].create({"name": "Composant hors Maroc", "is_storable": True,
                                               "categ_id": category.id})
        self._receive(other, 5, 10, company=main, at=noon - timedelta(days=10))
        out = self._deliver(other, 2, company=main, dest=other.with_company(main).property_stock_production, at=noon)
        out.date = april_10
        self.assertEqual(out.date, april_10)
