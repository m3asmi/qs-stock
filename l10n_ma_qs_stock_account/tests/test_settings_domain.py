from odoo.fields import Domain
from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from .common import StockMaCommon


@tagged("post_install", "-at_install")
class TestSettingsDomain(StockMaCommon):
    """Odoo 20 ne recopie pas sur un champ relié le domaine écrit en texte de sa source : le champ des
    Paramètres doit porter lui-même celui du compte des excédents d'inventaire."""

    def _offered(self, model, field, records):
        domain = self.env[model].fields_get([field], ["domain"])[field].get("domain") or []
        if isinstance(domain, str):
            # check_company ajoute [id] (société) ou [company_id] (Paramètres) au domaine.
            cid = self.company.id
            domain = safe_eval(domain, {"id": cid, "company_id": cid, "company_ids": [cid], "allowed_company_ids": [cid]})
        return self.env["account.account"].search(Domain(domain) & Domain("id", "in", records.ids))

    def test_inventory_gain_account_offers_income_accounts_only(self):
        Account = self.env["account.account"].with_company(self.company)
        income = Account.search([("account_type", "=", "income_other"), ("company_ids", "in", self.company.id)], limit=1)
        expense = Account.search([("account_type", "=", "expense"), ("company_ids", "in", self.company.id)], limit=1)
        self.assertTrue(income and expense)
        both = income | expense
        field = "l10n_ma_inventory_gain_account_id"
        self.assertEqual(self._offered("res.company", field, both), income)
        self.assertEqual(self._offered("res.config.settings", field, both), income)
