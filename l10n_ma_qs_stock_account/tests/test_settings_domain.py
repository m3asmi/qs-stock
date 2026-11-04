from odoo.fields import Domain
from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from .common import StockMaCommon


@tagged("post_install", "-at_install")
class TestSettingsDomain(StockMaCommon):
    """Odoo 20 ne recopie sur un champ relié ni le domaine écrit en texte de sa source ni son
    check_company : le champ des Paramètres doit porter lui-même ceux du compte des excédents d'inventaire."""

    def _offered(self, model, field, records, companies=None):
        domain = self.env[model].fields_get([field], ["domain"])[field].get("domain") or []
        if isinstance(domain, str):
            # check_company ajoute [id] (société) ou [company_id] (Paramètres) au domaine.
            cid = self.company.id
            domain = safe_eval(domain, {"id": cid, "company_id": cid, "company_ids": [cid], "allowed_company_ids": [cid]})
        Account = self.env["account.account"]
        if companies:
            # Toutes les sociétés de l'utilisateur ouvertes : seul le domaine du champ filtre.
            Account = Account.with_context(allowed_company_ids=companies.ids)
        return Account.search(Domain(domain) & Domain("id", "in", records.ids))

    def test_inventory_gain_account_offers_income_accounts_only(self):
        Account = self.env["account.account"].with_company(self.company)
        income = Account.search([("account_type", "=", "income_other"), ("company_ids", "in", self.company.id)], limit=1)
        expense = Account.search([("account_type", "=", "expense"), ("company_ids", "in", self.company.id)], limit=1)
        self.assertTrue(income and expense)
        both = income | expense
        field = "l10n_ma_inventory_gain_account_id"
        self.assertEqual(self._offered("res.company", field, both), income)
        self.assertEqual(self._offered("res.config.settings", field, both), income)

    def test_inventory_gain_account_of_another_company_not_offered(self):
        other = self._ma_company("Autre société QS", load_chart=False)
        Account = self.env["account.account"]
        mine = Account.with_company(self.company).search(
            [("account_type", "=", "income_other"), ("company_ids", "in", self.company.id)], limit=1)
        theirs = Account.with_company(other).create({
            "name": "Excédents autre société", "code": "758900", "account_type": "income_other",
            "company_ids": [other.id],
        })
        self.assertTrue(mine)
        companies = self.company | other
        field = "l10n_ma_inventory_gain_account_id"
        self.assertEqual(self._offered("res.company", field, mine | theirs, companies), mine)
        self.assertEqual(self._offered("res.config.settings", field, mine | theirs, companies), mine)
