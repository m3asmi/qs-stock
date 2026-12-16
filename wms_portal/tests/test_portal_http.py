# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""
HttpCase isolation tests for wms_portal.

Test Plan (red→green):
1. Portal user A on /my/stock: sees only own product name, not B's.
2. Portal user A on /my/stock/history (POST): sees own rows.
3. Portal user A: forged URL with a quant not belonging to A → 403/AccessError.
"""
from odoo.tests.common import HttpCase


def _wms_produit_stockable(env, nom):
    """Crée un produit stockable, avec sa catégorie ONSSA quand elle est exigée.

    `wms_onssa_ma` refuse toute marchandise stockable sans catégorie sanitaire.
    Ces fixtures passaient sans elle tant que `wms_portal` s'installait avant
    `wms_onssa_ma` ; l'ordre du graphe n'est pas un contrat. On regarde donc si le
    champ existe dans le registre au lieu de parier dessus.
    """
    vals = {"name": nom, "is_storable": True}
    if "wms_zone_category_id" in env["product.product"]._fields:
        categorie = env["wms.zone.category"].search([], limit=1)
        if not categorie:
            categorie = env["wms.zone.category"].create(
                {"name": "Catégorie Portail Test", "code": "PORTAIL_TEST"}
            )
        vals["wms_zone_category_id"] = categorie.id
    return env["product.product"].create(vals)


class TestPortalHttpIsolation(HttpCase):
    """Portal HTTP routes: owner isolation verified via test client."""

    def setUp(self):
        super().setUp()

        # Create owners and portal users
        env = self.env

        self.owner_a = env["res.partner"].create({"name": "HttpOwnerA025"})
        self.owner_b = env["res.partner"].create({"name": "HttpOwnerB025"})

        self.user_a = env["res.users"].create(
            {
                "name": "Http Portal A025",
                "login": "http_portal_a025",
                "email": "http_portal_a025@example.com",
                "partner_id": self.owner_a.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
                "password": "portal_a025_pw",
            }
        )
        self.user_b = env["res.users"].create(
            {
                "name": "Http Portal B025",
                "login": "http_portal_b025",
                "email": "http_portal_b025@example.com",
                "partner_id": self.owner_b.id,
                "group_ids": [(6, 0, [env.ref("base.group_portal").id])],
                "password": "portal_b025_pw",
            }
        )

        location = env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", env.company.id)],
            limit=1,
        )
        if not location:
            location = env["stock.location"].create(
                {"name": "TestHttp025", "usage": "internal"}
            )

        self.product_a = _wms_produit_stockable(env, "ProdHttpA025")
        self.product_b = _wms_produit_stockable(env, "ProdHttpB025")

        self.quant_a = env["stock.quant"].sudo().create(
            {
                "product_id": self.product_a.id,
                "location_id": location.id,
                "quantity": 8.0,
                "owner_id": self.owner_a.id,
            }
        )
        self.quant_b = env["stock.quant"].sudo().create(
            {
                "product_id": self.product_b.id,
                "location_id": location.id,
                "quantity": 3.0,
                "owner_id": self.owner_b.id,
            }
        )

    def test_portal_a_stock_page_isolation(self):
        """User A /my/stock shows A's product and NOT B's product."""
        self.authenticate("http_portal_a025", "portal_a025_pw")
        resp = self.url_open("/my/stock")
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("ProdHttpA025", body, "A should see own product")
        self.assertNotIn("ProdHttpB025", body, "A must not see B's product")

    def test_portal_a_stock_page_renders_own_lot_only(self):
        """User A /my/stock shows the lot of A's stock, never B's lot."""
        env = self.env
        lots = {}
        for owner, product, quant, name in (
            (self.owner_a, self.product_a, self.quant_a, "LotHttpA025"),
            (self.owner_b, self.product_b, self.quant_b, "LotHttpB025"),
        ):
            product.tracking = "lot"
            lots[owner] = env["stock.lot"].create(
                {"name": name, "product_id": product.id}
            )
            quant.sudo().lot_id = lots[owner]
        self.authenticate("http_portal_a025", "portal_a025_pw")
        resp = self.url_open("/my/stock")
        self.assertEqual(resp.status_code, 200)
        body = resp.text
        self.assertIn("LotHttpA025", body, "A should see the lot of its stock")
        self.assertNotIn("LotHttpB025", body, "A must not see B's lot")

    def test_portal_a_stock_page_table_is_responsive_and_accessible(self):
        """TASK-033: the result table is wrapped, and its headers scoped."""
        self.authenticate("http_portal_a025", "portal_a025_pw")
        resp = self.url_open("/my/stock")
        body = resp.text
        self.assertIn(
            'class="table-responsive"', body,
            "the stock table must be wrapped for small screens",
        )
        self.assertIn(
            '<th scope="col">', body,
            "table headers must carry scope=col",
        )

    def test_stock_history_breadcrumb_matches_my_stock(self):
        """TASK-033: both pages render the breadcrumb the same way.

        Before the fix, /my/stock/history did not set
        `breadcrumbs_searchbar`: portal_layout's own default breadcrumb
        block (the `o_portal container mt-3` wrapper) rendered in addition
        to the search bar, unlike /my/stock. Both pages must now render the
        breadcrumb identically, inside the search bar only.
        """
        self.authenticate("http_portal_a025", "portal_a025_pw")
        stock_resp = self.url_open("/my/stock")
        history_resp = self.url_open("/my/stock/history")
        self.assertEqual(stock_resp.status_code, 200)
        self.assertEqual(history_resp.status_code, 200)
        default_breadcrumb_wrapper = 'class="o_portal container mt-3"'
        self.assertNotIn(
            default_breadcrumb_wrapper, stock_resp.text,
            "My Stock already renders breadcrumbs inside the search bar",
        )
        self.assertNotIn(
            default_breadcrumb_wrapper, history_resp.text,
            "Stock History must render breadcrumbs the same way as My Stock",
        )

    def test_portal_a_history_get_renders(self):
        """User A /my/stock/history GET returns 200 (date picker form)."""
        self.authenticate("http_portal_a025", "portal_a025_pw")
        resp = self.url_open("/my/stock/history")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("history_date", resp.text, "Date picker input should be present")

    def test_xlsx_download_returns_xlsx_content_type(self):
        """User A /my/stock/history/xlsx returns xlsx mimetype."""
        import datetime
        self.authenticate("http_portal_a025", "portal_a025_pw")
        today = datetime.date.today().isoformat()
        resp = self.url_open(f"/my/stock/history/xlsx?history_date={today}")
        # Expect success (owner A has quants)
        self.assertEqual(resp.status_code, 200)
        ct = resp.headers.get("Content-Type", "")
        self.assertIn("spreadsheetml", ct, f"Expected xlsx content-type, got: {ct}")

    def test_pdf_download_returns_pdf_content_type(self):
        """User A /my/stock/history/pdf returns a PDF (TASK-025 test requirement)."""
        import datetime
        self.authenticate("http_portal_a025", "portal_a025_pw")
        today = datetime.date.today().isoformat()
        resp = self.url_open(f"/my/stock/history/pdf?history_date={today}")
        self.assertEqual(resp.status_code, 200)
        ct = resp.headers.get("Content-Type", "")
        self.assertIn("application/pdf", ct, f"Expected pdf content-type, got: {ct}")
        disposition = resp.headers.get("Content-Disposition", "")
        self.assertIn(".pdf", disposition)
        self.assertTrue(resp.content, "Body must not be empty")
        # En mode test, `_render_qweb_pdf` renvoie le HTML du rapport (pas de
        # conversion wkhtmltopdf sans `force_report_rendering`) : seul l'en-tête
        # HTTP est opposable ici, le binaire l'est en recette navigateur.
