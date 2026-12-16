# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""
ORM isolation tests for wms_portal.

Test Plan (red→green):
1. Setup two owners with quants.
2. As portal user A: search([]) on stock.quant returns only A-owned quants.
3. As portal user A: browse(b_quant_id).read() raises AccessError.
4. Internal user search([]) is not restricted by the new rule.
"""
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase

from .test_portal_http import _wms_produit_stockable


class TestPortalOrmIsolation(TransactionCase):
    """ORM-level: ir.rule blocks portal A from reading owner B quants."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env

        # Create two owner partners
        cls.owner_a = env["res.partner"].create({"name": "PortalOwnerA"})
        cls.owner_b = env["res.partner"].create({"name": "PortalOwnerB"})

        # Portal users for each owner
        cls.user_a = env["res.users"].create(
            {
                "name": "Portal User A",
                "login": "portal_a_025",
                "email": "portal_a_025@example.com",
                "partner_id": cls.owner_a.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
            }
        )
        cls.user_b = env["res.users"].create(
            {
                "name": "Portal User B",
                "login": "portal_b_025",
                "email": "portal_b_025@example.com",
                "partner_id": cls.owner_b.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
            }
        )

        # Internal location
        cls.location = env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", env.company.id)],
            limit=1,
        )
        if not cls.location:
            cls.location = env["stock.location"].create(
                {"name": "Test Loc 025", "usage": "internal"}
            )

        # Products — must be storable (is_storable=True) to have quants
        cls.product_a = _wms_produit_stockable(env, "ProductA025")
        cls.product_b = _wms_produit_stockable(env, "ProductB025")

        # Create quants using sudo (internal operation)
        cls.quant_a = env["stock.quant"].sudo().create(
            {
                "product_id": cls.product_a.id,
                "location_id": cls.location.id,
                "quantity": 10.0,
                "owner_id": cls.owner_a.id,
            }
        )
        cls.quant_b = env["stock.quant"].sudo().create(
            {
                "product_id": cls.product_b.id,
                "location_id": cls.location.id,
                "quantity": 5.0,
                "owner_id": cls.owner_b.id,
            }
        )

    def test_portal_a_sees_only_own_quants(self):
        """Portal user A search([]) returns A-owned quants, not B's."""
        quants = self.env["stock.quant"].with_user(self.user_a).search([])
        quant_ids = quants.ids
        self.assertIn(self.quant_a.id, quant_ids, "Portal A must see own quant")
        self.assertNotIn(
            self.quant_b.id, quant_ids, "Portal A must NOT see owner B quant"
        )

    def test_portal_a_cannot_read_b_quant_by_id(self):
        """Portal user A browsing owner B's quant id raises AccessError."""
        with self.assertRaises(AccessError):
            self.env["stock.quant"].with_user(self.user_a).browse(
                self.quant_b.id
            ).read(["quantity"])

    def test_internal_user_sees_all_quants(self):
        """Internal users are not restricted by the new portal rule."""
        # Run as the default admin/internal env
        quants = self.env["stock.quant"].search([])
        ids = quants.ids
        self.assertIn(self.quant_a.id, ids)
        self.assertIn(self.quant_b.id, ids)
