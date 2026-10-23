# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Le responsable logistique ouvre le rapport de double valorisation ; les niveaux
inférieurs n'y accèdent pas."""

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user

REPORT_FIELDS = [
    "stock_value",
    "account_value",
    "qty_at_date",
    "account_qty_at_date",
    "valuation_discrepancy",
    "qty_discrepancy",
]


class TestManagerValuationReport(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager = new_test_user(
            cls.env,
            login="responsable_valorisation",
            groups="stock.group_stock_user,wms_security.group_responsable_logistique",
        )
        cls.lower_levels = [
            new_test_user(
                cls.env,
                login=f"niveau_{level}_valorisation",
                groups=f"stock.group_stock_user,wms_security.group_{level}",
            )
            for level in ("cariste", "chef_equipe", "coordinateur_logistique")
        ]
        company = cls.env.ref("base.main_company")
        inventory = cls._account("asset_current", "Inventory", "wmsinv", company)
        grni = cls._account("equity", "Goods Received", "wmsgrni", company)
        journal = cls.env["account.journal"].create(
            {"name": "Stock journal", "type": "general", "code": "WMSVR"}
        )
        company.account_stock_journal_id = journal
        cls.supplier_location = cls.env.ref("stock.stock_location_suppliers")
        cls.supplier_location.valuation_account_id = grni
        category = cls.env["product.category"].create(
            {
                "name": "Valorisation temps réel",
                "property_stock_valuation_account_id": inventory.id,
                "property_valuation": "real_time",
                "property_cost_method": "fifo",
                "property_stock_journal": journal.id,
            }
        )
        vals = {
            "name": "Article valorisé",
            "categ_id": category.id,
            "is_storable": True,
            "type": "consu",
            "standard_price": 10.0,
            "valuation": "real_time",
        }
        # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
        # toute marchandise stockable.
        if "wms_zone_category_id" in cls.env["product.template"]._fields:
            zone_category = cls.env["wms.zone.category"].search([], limit=1)
            if not zone_category:
                zone_category = cls.env["wms.zone.category"].create(
                    {"name": "Catégorie Valorisation Test", "code": "VALORISATION_TEST"}
                )
            vals["wms_zone_category_id"] = zone_category.id
        cls.product = cls.env["product.template"].create(vals).product_variant_ids
        cls._receive(cls.product, 1.0)

    @classmethod
    def _account(cls, account_type, name, code, company):
        return cls.env["account.account"].create(
            {
                "name": name,
                "code": code,
                "account_type": account_type,
                "company_ids": [fields.Command.link(company.id)],
            }
        )

    @classmethod
    def _receive(cls, product, qty):
        # A move without picking: `wms_reception_control`, when installed,
        # refuses to validate a reception without its control sheet.
        move = cls.env["stock.move"].create(
            {
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": qty,
                "price_unit": 10.0,
                "reference": "Réception valorisée",
                "location_id": cls.supplier_location.id,
                "location_dest_id": cls.env.ref("stock.stock_location_stock").id,
            }
        )
        move._action_confirm()
        move.quantity = qty
        move.picked = True
        move._action_done()

    def _assert_report_figures(self, row):
        self.assertEqual(row["stock_value"], 10.0)
        self.assertEqual(row["account_value"], 10.0)
        self.assertEqual(row["qty_at_date"], 1.0)
        self.assertEqual(row["account_qty_at_date"], 1.0)
        self.assertEqual(row["valuation_discrepancy"], 0.0)
        self.assertEqual(row["qty_discrepancy"], 0.0)

    def test_manager_reads_the_report_figures(self):
        self.env.invalidate_all()
        (row,) = self.product.with_user(self.manager).read(REPORT_FIELDS)
        self._assert_report_figures(row)

    def test_manager_opens_the_report_at_a_date(self):
        self.env.invalidate_all()
        wizard = (
            self.env["stock.valuation.history"]
            .with_user(self.manager)
            .create({"inventory_datetime": fields.Datetime.now()})
        )
        action = wizard.open_at_date()
        products = (
            self.env[action["res_model"]]
            .with_user(self.manager)
            .with_context(**action["context"])
        )
        rows = products.search_read(
            action["domain"] + [("id", "=", self.product.id)], REPORT_FIELDS
        )
        self.assertEqual(len(rows), 1)
        self._assert_report_figures(rows[0])

    def test_manager_sees_no_valued_move_of_another_company(self):
        other = self.env["res.company"].create({"name": "Autre société valorisée"})
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", other.id)], limit=1
        )
        env = self.env(
            context=dict(self.env.context, allowed_company_ids=other.ids), su=True
        )
        move = env["stock.move"].create(
            {
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 2.0,
                "reference": "Réception autre société",
                "company_id": other.id,
                "location_id": self.supplier_location.id,
                "location_dest_id": warehouse.lot_stock_id.id,
            }
        )
        move._action_confirm()
        move.quantity = 2.0
        move.picked = True
        move._action_done()
        self.env.invalidate_all()
        # Sanity: the OCA compute under sudo does pick the other company's move.
        self.assertIn(move, self.product.sudo().valuation_move_ids)
        self.env.invalidate_all()
        moves = self.product.with_user(self.manager).valuation_move_ids
        self.assertTrue(moves)
        self.assertNotIn(move.id, moves.ids)
        # Neither the other company's location nor its company in the context
        # bring its stock into the manager's figures.
        self.env.invalidate_all()
        located = self.product.with_user(self.manager).with_context(
            location=warehouse.lot_stock_id.id
        )
        try:
            qty = located.qty_at_date
        except AccessError:
            qty = None
        self.assertIn(qty, (None, 0.0))
        self.env.invalidate_all()
        forged = self.product.with_user(self.manager).with_context(
            allowed_company_ids=other.ids
        )
        with self.assertRaises(AccessError):
            forged.read(["qty_at_date"])

    def test_manager_gets_no_read_access_on_journal_items(self):
        with self.assertRaises(AccessError):
            self.env["account.move.line"].with_user(self.manager).check_access("read")

    def test_lower_levels_are_refused(self):
        for user in self.lower_levels:
            with self.subTest(user=user.login):
                self.env.invalidate_all()
                with self.assertRaises(AccessError):
                    self.product.with_user(user).read(["account_value"])
