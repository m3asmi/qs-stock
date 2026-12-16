import logging
from datetime import date, datetime, time, timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import format_date

from odoo.addons.l10n_ma_qs_stock_account import _l10n_ma_stock_post_init
from odoo.addons.l10n_ma_qs_stock_account.wizard.stock_closing_wizard import INVENTORY_REPORT

from .common import StockMaCommon

LOGGER = "odoo.addons.l10n_ma_qs_stock_account.models.res_company"
# (stock account, expense account, variation account) of D-10 (tasks/FEAT-20-stock-valorise-ma.md).
LINKS = [
    ("pcg_3111", "pcg_6111", "pcg_6114"),
    ("pcg_3112", "pcg_6112", "pcg_6114"),
    ("pcg_31211", "pcg_61211", "pcg_61241"),
    ("pcg_31212", "pcg_61212", "pcg_61241"),
    *((f"pcg_3122{n}", f"pcg_6122{n}", "pcg_61242") for n in range(1, 8)),
    *((f"pcg_3123{n}", f"pcg_6123{n}", "pcg_61243") for n in range(1, 4)),
]


@tagged("post_install", "-at_install")
class TestStockSetupAndMethod(StockMaCommon):
    """SAA-1.1.3 (accounts and families), D5 (average for a blank company only), D6 (lock and
    method wizard), invariant 3 (standard refused on valued families)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # An active company: a family at standard cost with goods moved before the module meets it
        # (the chart, and with it this module's setup, comes after the moves).
        cls.active = cls._ma_company("Société active", load_chart=False)
        cls.std_category = cls._category("Standard", method="standard", company=cls.active)
        cls.std_product = cls._product("Article standard", cls.std_category, company=cls.active,
                                       standard_price=10)
        cls._receive(cls.std_product, 10, 10, company=cls.active)
        cls._receive(cls.std_product, 10, 20, company=cls.active)
        cls.std_out = cls._deliver(cls.std_product, 5, company=cls.active)
        cls._load_ma_chart(cls.active)
        cls.manager = cls._user("ma_stock_manager", "account.group_account_manager",
                                cls.company | cls.active)
        cls.accountant = cls._user("ma_stock_accountant", "account.group_account_user",
                                   cls.company | cls.active)

    def _value(self, product, company):
        self.env.invalidate_all()
        return product.with_company(company).with_context(allowed_company_ids=company.ids).total_value

    def _wizard(self, user=None, company=None, **vals):
        company = company or self.active
        env = self.env(context=dict(self.env.context, allowed_company_ids=company.ids))
        return env["l10n_ma.stock.cost.method.wizard"].with_user(user or self.manager).create({
            "company_id": company.id, **vals,
        })

    # SAA-1.1.3, D3: accounts of each family, empty fields only

    def test_blank_company_accounts_and_average(self):
        for company in (self.company, self.active):
            for stock, expense, variation in LINKS:
                account = self._account(stock, company)
                self.assertEqual(account.account_stock_expense_id, self._account(expense, company), stock)
                self.assertEqual(account.account_stock_variation_id, self._account(variation, company), stock)
        # D5: the blank company goes to average, its families included
        self.assertEqual(self.company.cost_method, "average")
        categories = self.env["product.category"].with_company(self.company).search([])
        self.assertNotIn("standard", categories.mapped("property_cost_method"))

    def test_active_company_not_converted(self):
        self.assertEqual(self.active.cost_method, "standard")
        self.assertEqual(self.std_category.with_company(self.active).property_cost_method, "standard")
        self.assertEqual(self._value(self.std_product, self.active), 150)

    def test_divergent_link_kept_and_reported(self):
        goods = self._account("pcg_3111")
        other = self._account("pcg_6118")
        goods.account_stock_variation_id = other
        with self.assertLogs(LOGGER, level=logging.WARNING) as logs:
            _l10n_ma_stock_post_init(self.env)
        self.assertIn("3111", "\n".join(logs.output))
        self.assertEqual(goods.account_stock_variation_id, other)
        self.assertEqual(goods.account_stock_expense_id, self._account("pcg_6111"))
        # replayable: a second run changes nothing and converts nothing more
        self.company._l10n_ma_stock_setup()
        self.assertEqual(goods.account_stock_variation_id, other)
        self.assertEqual(self.active.cost_method, "standard")

    # Invariant 3: standard refused on a family of valued goods

    def test_standard_refused_on_valued_family_by_category(self):
        category = self._category("Négoce")
        self._product("Article stocké", category)
        with self.assertRaisesRegex(UserError, "standard"):
            category.with_company(self.company).property_cost_method = "standard"
        # a family without goods held in stock: allowed
        services = self._category("Prestations")
        self.env["product.product"].create({"name": "Service", "type": "service", "categ_id": services.id})
        services.with_company(self.company).property_cost_method = "standard"
        self.assertEqual(services.with_company(self.company).property_cost_method, "standard")

    def test_standard_refused_by_product(self):
        standard = self._category("Standard vide", method="standard")
        with self.assertRaisesRegex(UserError, "standard"):
            self._product("Nouvel article", standard)
        consumable = self.env["product.product"].create({"name": "Consommable", "categ_id": standard.id})
        self.assertFalse(consumable.is_storable)
        with self.assertRaisesRegex(UserError, "standard"):
            consumable.is_storable = True
        stored = self._product("Article moyen", self._category("Moyen"))
        with self.assertRaisesRegex(UserError, "standard"):
            stored.categ_id = standard

    def test_inventory_refused_while_standard_family_remains(self):
        wizard = self.env["l10n_ma.stock.closing.wizard"].with_context(
            allowed_company_ids=self.active.ids).create({"company_id": self.active.id})
        with self.assertRaisesRegex(UserError, "standard"):
            wizard.action_print_inventory()
        # the report's own route (/report/pdf) renders through the same data
        with self.assertRaisesRegex(UserError, "standard"):
            wizard.env["ir.actions.report"]._render_qweb_html(INVENTORY_REPORT, wizard.ids)

    # D6: the lock, and its one way out

    def test_company_guard_reads_families_following_the_company(self):
        # a family given a method in another company only: unset here, it reads the company's
        # method through ir.default
        family = self.env["product.category"].with_company(self.main_company).create(
            {"name": "Suit la société", "property_cost_method": "fifo"})
        self.assertEqual(family.with_company(self.company).property_cost_method, "average")
        self.assertIn(family, self.company._l10n_ma_stock_following_categories())
        product = self._product("Article qui suit", family)
        self._receive(product, 2, 10)
        with self.assertRaisesRegex(UserError, "assistant"):
            self.company.cost_method = "fifo"

    def test_lock_after_move_category_and_company(self):
        category = self._category("Verrouillée")
        product = self._product("Article mouvementé", category)
        free = self._category("Libre")
        free.with_company(self.company).property_cost_method = False
        follower = self._product("Article sans méthode propre", free)
        self._receive(product, 5, 10)
        self._receive(follower, 5, 10)
        with self.assertRaisesRegex(UserError, "assistant"):
            category.with_company(self.company).property_cost_method = "fifo"
        with self.assertRaisesRegex(UserError, "assistant"):
            self.company.cost_method = "fifo"
        # no move done: changed freely
        untouched = self._category("Sans mouvement")
        self._product("Article neuf", untouched)
        untouched.with_company(self.company).property_cost_method = "fifo"

    def test_lock_product_changing_category(self):
        average = self._category("Moyenne A")
        product = self._product("Article déplacé", average)
        self._receive(product, 4, 10)
        with self.assertRaisesRegex(UserError, "assistant"):
            product.categ_id = self._category("FIFO", method="fifo")
        other_average = self._category("Moyenne B")
        product.categ_id = other_average
        self.assertEqual(product.categ_id, other_average)

    def test_lock_counts_archived_products(self):
        category = self._category("Archivée")
        product = self._product("Article archivé", category)
        free = self._category("Libre archivée")
        free.with_company(self.company).property_cost_method = False
        follower = self._product("Suiveur archivé", free)
        self._receive(product, 3, 10)
        self._receive(follower, 3, 10)
        (product | follower).action_archive()
        with self.assertRaisesRegex(UserError, "assistant"):
            category.with_company(self.company).property_cost_method = "fifo"
        with self.assertRaisesRegex(UserError, "assistant"):
            self.company.cost_method = "fifo"
        # nor standard on a family whose goods are archived
        stocked = self._category("Archivée sans mouvement")
        idle = self._product("Article archivé neuf", stocked)
        idle.action_archive()
        with self.assertRaisesRegex(UserError, "standard"):
            stocked.with_company(self.company).property_cost_method = "standard"

    def test_shared_product_checked_in_each_company_where_it_moved(self):
        # a product of all companies, moved in the active company only, changed from the blank one
        shared_family = self._category("Partagée")
        shared_family.with_company(self.active).property_cost_method = "average"
        fifo = self._category("FIFO partagée", method="fifo")
        product = self.env["product.product"].create({
            "name": "Article partagé", "is_storable": True, "categ_id": shared_family.id})
        self.assertFalse(product.company_id)
        self._receive(product, 5, 10, company=self.active)
        with self.assertRaisesRegex(UserError, "Société active"):
            product.categ_id = fifo
        wizard = self._wizard(company=self.company, scope="product", product_tmpl_id=product.product_tmpl_id.id,
                              new_categ_id=fifo.id, date_effect=fields.Date.context_today(self.env.user))
        with self.assertRaisesRegex(UserError, "partagé"):
            wizard.action_compute_impact()

    def test_wizard_impact_then_apply_150_to_225(self):
        wizard = self._wizard(scope="category", categ_id=self.std_category.id, cost_method="average",
                              date_effect=fields.Date.context_today(self.env.user))
        wizard.action_compute_impact()
        self.assertRecordValues(wizard, [{
            "value_before": 150.0, "value_after": 225.0, "value_gap": 75.0, "revalued_count": 1,
        }])
        wizard.justification = "Passage au CMUP demandé par le CGNC pour les stocks de négoce."
        # a gap written on the wizard is not the one posted: the validated one is
        wizard.value_gap = 0.0
        wizard.action_apply()
        self.assertEqual(wizard.value_gap, 75.0)
        self.assertEqual(self.std_category.with_company(self.active).property_cost_method, "average")
        self.assertEqual(self._value(self.std_product, self.active), 225)
        self.assertEqual(self.std_out.value, -75)
        message = self.std_category.message_ids.filtered(lambda m: "Passage au CMUP" in str(m.body))
        self.assertTrue(message)
        self.assertIn("225", str(message.body))
        self.assertRegex(str(message.body), r"75[.,]00")
        # no family at standard cost is left: the inventory is allowed
        self.active._l10n_ma_stock_check_no_standard_family()

    def test_wizard_refusals(self):
        today = fields.Date.context_today(self.env.user)
        with self.assertRaises(AccessError):
            self._wizard(user=self.accountant, scope="category", categ_id=self.std_category.id,
                         cost_method="average", date_effect=today)
        wizard = self._wizard(scope="category", categ_id=self.std_category.id, cost_method="average")
        with self.assertRaisesRegex(UserError, "date d'effet"):
            wizard.action_compute_impact()
        wizard.date_effect = today
        with self.assertRaisesRegex(UserError, "incidence"):
            wizard.action_apply()
        wizard.action_compute_impact()
        with self.assertRaisesRegex(UserError, "justification"):
            wizard.action_apply()
        wizard.cost_method = "fifo"
        wizard.justification = "Changement"
        with self.assertRaisesRegex(UserError, "incidence"):
            wizard.action_apply()
        self.assertEqual(self.std_category.with_company(self.active).property_cost_method, "standard")
        # the effective date follows the last stock closing
        category = self._category("Clôturée")
        product = self._product("Article clôturé", category)
        self._receive(product, 2, 50)
        self.company.action_close_stock_valuation(at_date=today, auto_post=True)
        closed = self._wizard(company=self.company, scope="category", categ_id=category.id,
                              cost_method="fifo", date_effect=today)
        with self.assertRaisesRegex(UserError, "clôture"):
            closed.action_compute_impact()
        closed.date_effect = today + timedelta(days=1)
        with self.assertRaisesRegex(UserError, "postérieure"):
            closed.action_compute_impact()

    def test_wizard_product_scope_moves_the_product(self):
        average = self._category("Moyenne C")
        fifo = self._category("FIFO C", method="fifo")
        product = self._product("Article reclassé", average)
        self._receive(product, 100, 10)
        self._receive(product, 100, 12)
        self._deliver(product, 50)
        self.assertAlmostEqual(self._value(product, self.company), 1650)
        wizard = self._wizard(company=self.company, scope="product", product_tmpl_id=product.product_tmpl_id.id,
                              new_categ_id=fifo.id, date_effect=fields.Date.context_today(self.env.user),
                              justification="Famille mal affectée à la création de l'article.")
        wizard.action_compute_impact()
        self.assertRecordValues(wizard, [{"value_before": 1650.0, "value_after": 1700.0, "value_gap": 50.0}])
        wizard.action_apply()
        self.assertEqual(product.categ_id, fifo)
        self.assertAlmostEqual(self._value(product, self.company), 1700)
        self.assertTrue(product.product_tmpl_id.message_ids.filtered(
            lambda m: "Famille mal affectée" in str(m.body)))

    def test_wizard_converts_a_standard_family_after_a_closing(self):
        # the inventory of the closing cannot be printed while the family stays at standard cost: the
        # wizard, its way out, does not ask for it then
        yesterday = fields.Date.context_today(self.env.user) - timedelta(days=1)
        family = self._category("Moyenne de B hier", company=self.active)
        other = self._product("Article de B hier", family, company=self.active)
        self._receive(other, 2, 10, company=self.active, at=datetime.combine(yesterday, time(12)))
        self.active.action_close_stock_valuation(at_date=yesterday, auto_post=True)
        self.assertTrue(self.active._l10n_ma_stock_standard_family_left())
        wizard = self._wizard(scope="category", categ_id=self.std_category.id, cost_method="average",
                              date_effect=fields.Date.context_today(self.env.user),
                              justification="Sortie du coût standard après la clôture d'hier.")
        wizard.action_compute_impact()
        self.assertRecordValues(wizard, [{"value_before": 150.0, "value_after": 225.0}])
        wizard.action_apply()
        self.assertEqual(self.std_category.with_company(self.active).property_cost_method, "average")
        self.assertEqual(self._value(self.std_product, self.active), 225)

    def test_wizard_replays_the_company_alone(self):
        # the review's case: an older receipt of the shared product in the other company must not
        # enter this company's FIFO opening stack, though both companies are allowed
        today = fields.Date.context_today(self.env.user)
        family = self._category("Moyenne partagée A")
        product = self.env["product.product"].create({
            "name": "Article des deux sociétés", "is_storable": True, "categ_id": family.id})
        # average in the active company too: a first receipt at standard cost is refused there
        family.with_company(self.active).property_cost_method = "average"
        self._receive(product, 10, 100, company=self.active,
                      at=datetime.combine(today - timedelta(days=1), time(12)))
        self._receive(product, 10, 10)
        out = self._deliver(product, 5)
        self.assertAlmostEqual(out.value, -50)
        both = self.env(context=dict(self.env.context, allowed_company_ids=(self.company | self.active).ids))
        wizard = both["l10n_ma.stock.cost.method.wizard"].with_user(self.manager).create({
            "company_id": self.company.id, "scope": "category", "categ_id": family.id, "cost_method": "fifo",
            "date_effect": today, "justification": "FIFO pour la société A seule.",
        })
        wizard.action_compute_impact()
        wizard.action_apply()
        self.assertAlmostEqual(out.value, -50)

    def test_wizard_proceeds_when_the_closing_inventory_has_a_gap(self):
        # a gap keeps the inventory provisional, archived nowhere: the wizard does not wait for it
        yesterday = fields.Date.context_today(self.env.user) - timedelta(days=1)
        family = self._category("Clôturée avec écart")
        product = self._product("Article à écart", family)
        self._receive(product, 4, 10, at=datetime.combine(yesterday, time(12)))
        closing = self.company.action_close_stock_valuation(at_date=yesterday, auto_post=True)
        closing = self.env["account.move"].browse(closing["res_id"])
        entry = self.env["account.move"].create({
            "date": yesterday,
            "journal_id": closing.journal_id.id,
            "line_ids": [
                Command.create({"account_id": self._account("pcg_31211").id, "debit": 5.0}),
                Command.create({"account_id": self._account("pcg_61241").id, "credit": 5.0}),
            ],
        })
        entry.action_post()
        wizard = self._wizard(company=self.company, scope="category", categ_id=family.id, cost_method="fifo",
                              date_effect=fields.Date.context_today(self.env.user))
        wizard.action_compute_impact()
        self.assertTrue(wizard.impact_ready)

    def test_wizard_product_of_another_company_refused(self):
        family = self._category("Moyenne de B", company=self.active)
        product = self._product("Article de B", family, company=self.active, company_id=self.active.id)
        wizard = self._wizard(company=self.company, scope="product", product_tmpl_id=product.product_tmpl_id.id,
                              new_categ_id=self._category("FIFO de A", method="fifo").id,
                              date_effect=fields.Date.context_today(self.env.user))
        with self.assertRaisesRegex(UserError, "Choisissez un article"):
            wizard.action_compute_impact()

    def test_wizard_company_scope_refreshes_the_cost(self):
        # FIFO to average on the goods following the company: the average value reads the
        # quantity times the cost (stock_account product.py:378-381), which must be refreshed
        self.company.cost_method = "fifo"
        family = self._category("Suit la société A", method=False)
        product = self._product("Article au défaut A", family, standard_price=10)
        self._receive(product, 10, 10)
        self._receive(product, 10, 20)
        self._deliver(product, 5)
        self.assertAlmostEqual(self._value(product, self.company), 250)
        wizard = self._wizard(company=self.company, scope="company", cost_method="average",
                              date_effect=fields.Date.context_today(self.env.user),
                              justification="Coût moyen pondéré pour toute la société.")
        wizard.action_compute_impact()
        self.assertRecordValues(wizard, [{"value_before": 250.0, "value_after": 225.0}])
        wizard.action_apply()
        self.assertAlmostEqual(self._value(product, self.company), 225)
        self.assertAlmostEqual(product.with_company(self.company).standard_price, 15)

    def test_wizard_company_scope_refreshes_the_lot_cost(self):
        # a product valued by lot, following the company: after FIFO to average, its lot costs the
        # new average and the next issue reads it
        self.company.cost_method = "fifo"
        family = self._category("Suit la société, par lot", method=False)
        product = self._product("Article valorisé par lot", family, tracking="lot", lot_valuated=True)
        lot = self.env["stock.lot"].create({"name": "LOT-CMUP", "product_id": product.id})
        self._receive(product, 10, 10, lot=lot)
        self._receive(product, 10, 20, lot=lot)
        self._deliver(product, 5, lot=lot)
        wizard = self._wizard(company=self.company, scope="company", cost_method="average",
                              date_effect=fields.Date.context_today(self.env.user),
                              justification="Coût moyen pondéré pour les articles suivis par lot.")
        wizard.action_compute_impact()
        self.assertRecordValues(wizard, [{"value_before": 250.0, "value_after": 225.0}])
        wizard.action_apply()
        self.assertAlmostEqual(lot.with_company(self.company).standard_price, 15)
        self.assertAlmostEqual(self._deliver(product, 3, lot=lot).value, -45)

    def test_wizard_replays_archived_products(self):
        family = self._category("Moyenne archivée")
        product = self._product("Article archivé rejoué", family)
        self._receive(product, 100, 10)
        self._receive(product, 100, 12)
        out = self._deliver(product, 50)
        self.assertAlmostEqual(out.value, -550)
        product.action_archive()
        wizard = self._wizard(company=self.company, scope="category", categ_id=family.id, cost_method="fifo",
                              date_effect=fields.Date.context_today(self.env.user),
                              justification="FIFO pour les articles archivés aussi.")
        wizard.action_compute_impact()
        self.assertRecordValues(wizard, [{"value_before": 1650.0, "value_after": 1700.0, "revalued_count": 1}])
        wizard.action_apply()
        self.assertAlmostEqual(out.value, -500)

    def test_wizard_needs_the_archived_inventory_of_the_last_closing(self):
        yesterday = fields.Date.context_today(self.env.user) - timedelta(days=1)
        family = self._category("Clôturée hier")
        product = self._product("Article clôturé hier", family)
        self._receive(product, 4, 10, at=datetime.combine(yesterday, time(12)))
        self.company.action_close_stock_valuation(at_date=yesterday, auto_post=True)
        wizard = self._wizard(company=self.company, scope="category", categ_id=family.id, cost_method="fifo",
                              date_effect=fields.Date.context_today(self.env.user))
        with self.assertRaisesRegex(UserError, "Imprimez d'abord l'inventaire"):
            wizard.action_compute_impact()
        closing_wizard = self.env(context=dict(self.env.context, allowed_company_ids=self.company.ids))[
            "l10n_ma.stock.closing.wizard"].with_user(self.accountant).create(
            {"company_id": self.company.id, "date": yesterday})
        with self.allow_pdf_render():
            self.assertEqual(closing_wizard.action_print_inventory()["type"], "ir.actions.act_url")
        wizard.action_compute_impact()
        self.assertTrue(wizard.impact_ready)

    def test_wizard_closing_day_is_the_utc_day_of_the_closing(self):
        """The closing of 31 March ends at 23:59:59 UTC, already 1 April in Tokyo: for a manager there,
        the day after the closing is 1 April, and both messages print 31 March."""
        march_31 = date(2026, 3, 31)
        family = self._category("Clôturée le 31 mars")
        product = self._product("Article clôturé le 31 mars", family)
        self._receive(product, 4, 10, at=datetime(2026, 3, 31, 12))
        self.company.action_close_stock_valuation(at_date=march_31, auto_post=True)
        # 1 April, 03:00 UTC: noon in Tokyo
        with self.mock_datetime_and_now("2026-04-01 03:00:00"):
            wizard = self._wizard(company=self.company, scope="category", categ_id=family.id,
                                  cost_method="fifo", date_effect=march_31).with_context(tz="Asia/Tokyo")
            self.assertEqual(fields.Date.context_today(wizard), date(2026, 4, 1))
            day = format_date(wizard.env, march_31)
            with self.assertRaisesRegex(UserError, f"dernière clôture de stock, du {day}"):
                wizard.action_compute_impact()
            # the next day passes the closing rule and stops at the inventory of that same closing
            wizard.date_effect = march_31 + timedelta(days=1)
            with self.assertRaisesRegex(UserError, f"Imprimez d'abord l'inventaire détaillé de la clôture du {day}"):
                wizard.action_compute_impact()

    # Follow-ups of the review (tasks/FIX-20-stock-valorise-suites.md)

    def test_lock_holds_a_moved_product_made_non_storable(self):
        # non storable, FIFO family, storable again: the method would change without the wizard
        family = self._category("Moyenne non stockée")
        product = self._product("Article rendu non stocké", family)
        self._receive(product, 3, 10)
        product.is_storable = False
        with self.assertRaisesRegex(UserError, "assistant"):
            product.categ_id = self._category("FIFO non stockée", method="fifo")
        # the family's own method too
        with self.assertRaisesRegex(UserError, "assistant"):
            family.with_company(self.company).property_cost_method = "fifo"

    def test_standard_refused_at_the_first_valued_move(self):
        # a family at standard cost in the `ma` company B only; a shared product created in A, where
        # it follows A's average cost
        family = self._category("Standard de B seule", method="standard", company=self.active)
        product = self.env["product.product"].create({
            "name": "Partagé créé dans A", "is_storable": True, "categ_id": family.id})
        self.assertFalse(product.company_id)
        with self.assertRaisesRegex(UserError, "standard"):
            self._receive(product, 2, 10, company=self.active)
        # a product of a company outside the `ma` chart, moved into B
        env = self.env(context=dict(self.env.context, allowed_company_ids=self.main_company.ids))
        foreign = env["product.product"].create({
            "name": "Article hors Maroc", "is_storable": True, "categ_id": family.id,
            "company_id": self.main_company.id})
        with self.assertRaisesRegex(UserError, "standard"):
            foreign.product_tmpl_id.company_id = self.active

    def test_value_correction_before_the_method_change_refused(self):
        # Odoo replays a corrected move with the current method (stock_account product_value.py:
        # 110-121): a move dated before the last change of method is corrected by a manual entry
        today = fields.Date.context_today(self.env.user)
        noon = datetime.combine(today, time(12))
        family = self._category("Moyenne corrigée")
        product = self._product("Article corrigé", family)
        first = self._receive(product, 10, 10, at=noon - timedelta(days=5))
        self._receive(product, 10, 20, at=noon - timedelta(days=4))
        self._deliver(product, 5, at=noon - timedelta(days=3))
        effect = today - timedelta(days=2)
        wizard = self._wizard(company=self.company, scope="category", categ_id=family.id, cost_method="fifo",
                              date_effect=effect, justification="FIFO après la livraison.")
        wizard.action_compute_impact()
        wizard.action_apply()
        self.assertEqual(self.company.l10n_ma_stock_revaluation_date, effect)
        with self.assertRaisesRegex(UserError, "écriture manuelle"):
            first.value_manual = 120
        self.assertAlmostEqual(first.value, 100)
        # the native "adjust valuation" path gives the move by default_move_id
        with self.assertRaisesRegex(UserError, "écriture manuelle"):
            self.env["product.value"].with_context(default_move_id=first.id).create({"value": 120})
        self.assertAlmostEqual(first.value, 100)
        later = self._receive(product, 5, 30)
        later.value_manual = 160
        self.assertAlmostEqual(later.value, 160)

    def test_cost_change_replaying_moves_before_the_method_change_refused(self):
        # a cost change creates a value without move that replays the FIFO stack from its oldest
        # receipt (stock_account product.py:213-239, product_value.py:113-120)
        today = fields.Date.context_today(self.env.user)
        noon = datetime.combine(today, time(12))
        family = self._category("FIFO puis moyenne", method="fifo")
        product = self._product("Article recosté", family)
        self._receive(product, 10, 10, at=noon - timedelta(days=5))
        self._receive(product, 10, 20, at=noon - timedelta(days=4))
        self._deliver(product, 5, at=noon - timedelta(days=3))
        wizard = self._wizard(company=self.company, scope="category", categ_id=family.id, cost_method="average",
                              date_effect=today - timedelta(days=2), justification="Moyenne après la livraison.")
        wizard.action_compute_impact()
        wizard.action_apply()
        priced = product.with_company(self.company)
        with self.assertRaisesRegex(UserError, "écriture manuelle"):
            priced.standard_price = 50

    def test_revaluation_date_written_by_the_wizard_only(self):
        before = self.company.l10n_ma_stock_revaluation_date
        for value in (False, fields.Date.context_today(self.env.user)):
            with self.assertRaisesRegex(UserError, "assistant"):
                self.company.sudo().write({"l10n_ma_stock_revaluation_date": value})
        self.assertEqual(self.company.l10n_ma_stock_revaluation_date, before)
