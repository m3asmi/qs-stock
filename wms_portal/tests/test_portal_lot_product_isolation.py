# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""A portal client reads only the lots and articles its own stock holds."""
from odoo.exceptions import AccessError
from odoo.tests import new_test_user
from odoo.tests.common import TransactionCase

from .test_portal_http import _wms_produit_stockable


class TestPortalLotProductIsolation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.owner_a = env["res.partner"].create({"name": "LotOwnerA"})
        cls.owner_b = env["res.partner"].create({"name": "LotOwnerB"})
        cls.user_a = new_test_user(
            env,
            login="portal_lot_a",
            groups="base.group_portal",
            partner_id=cls.owner_a.id,
        )
        location = env["stock.location"].create(
            {"name": "Portal Lot Loc", "usage": "internal"}
        )
        cls.product_a = _wms_produit_stockable(env, "LotProductA")
        cls.product_b = _wms_produit_stockable(env, "LotProductB")
        (cls.product_a | cls.product_b).tracking = "lot"
        Lot = env["stock.lot"]
        cls.lot_a = Lot.create({"name": "LOT-PORTAL-A", "product_id": cls.product_a.id})
        cls.lot_b = Lot.create({"name": "LOT-PORTAL-B", "product_id": cls.product_b.id})
        for product, lot, owner in (
            (cls.product_a, cls.lot_a, cls.owner_a),
            (cls.product_b, cls.lot_b, cls.owner_b),
        ):
            env["stock.quant"].sudo().create(
                {
                    "product_id": product.id,
                    "lot_id": lot.id,
                    "location_id": location.id,
                    "quantity": 4.0,
                    "owner_id": owner.id,
                }
            )

    def _cases(self):
        return (
            ("stock.lot", self.lot_a, self.lot_b),
            ("product.product", self.product_a, self.product_b),
            (
                "product.template",
                self.product_a.product_tmpl_id,
                self.product_b.product_tmpl_id,
            ),
        )

    def test_portal_client_reads_its_own_lot_and_article(self):
        for model, own, _other in self._cases():
            with self.subTest(model=model):
                records = self.env[model].with_user(self.user_a).browse(own.id)
                self.assertTrue(records.read(["display_name"]))

    def test_portal_client_cannot_read_another_clients_lot_or_article(self):
        for model, _own, other in self._cases():
            records = self.env[model].with_user(self.user_a).browse(other.id)
            with self.subTest(model=model), self.assertRaises(AccessError):
                records.read(["display_name"])

    def test_portal_search_returns_only_its_own(self):
        for model, own, other in self._cases():
            with self.subTest(model=model):
                found = self.env[model].with_user(self.user_a).search(
                    [("id", "in", (own | other).ids)]
                )
                self.assertEqual(found, own)

    def test_portal_client_cannot_write_its_own_lot(self):
        with self.assertRaises(AccessError):
            self.lot_a.with_user(self.user_a).write({"name": "LOT-RENAMED"})

    def test_internal_stock_user_still_reads_both(self):
        stock_user = new_test_user(
            self.env, login="lot_stock_user", groups="stock.group_stock_user"
        )
        for model, own, other in self._cases():
            with self.subTest(model=model):
                found = self.env[model].with_user(stock_user).search(
                    [("id", "in", (own | other).ids)]
                )
                self.assertEqual(found, own | other)
