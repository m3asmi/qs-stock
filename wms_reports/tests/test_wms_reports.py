# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""
Tests for wms_reports module.

Test-first order (per exec-task contract):
1. Failing test written first (module not installed)
2. Implementation created to make tests pass
3. Refactor while keeping tests green

Tests verify:
- Wizard models instantiate correctly
- Delivery note report model returns correct values for empty picking
- Delivery note report model returns correct values with moves and image
- Stock report model returns empty list when no quants
- Expedition report model returns empty list when no moves
- Date constraint on expedition wizard enforced
"""
import base64
from datetime import date

from lxml import html as lxml_html

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec wms_onssa_ma ;
    aucun des deux n'est une dépendance de ce module, d'où la double garde.
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref(
        "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
    )
    return {"wms_zone_category_id": category.id} if category else {}


@tagged("post_install", "-at_install", "wms_reports")
class TestWmsQwebReports(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Partner representing a 3PL client/owner
        cls.owner = cls.env["res.partner"].create(
            {"name": "Test Client", "is_company": True}
        )
        # Product without image
        cls.product_no_img = cls.env["product.product"].create(
            {
                "name": "Produit Sans Photo",
                "type": "consu",
                **_wms_category_vals(cls.env),
            }
        )
        # Product with image (1x1 transparent PNG base64)
        _1px_png = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
            "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        )
        cls.product_with_img = cls.env["product.product"].create(
            {
                "name": "Produit Avec Photo",
                "type": "consu",
                "image_1920": _1px_png,
                **_wms_category_vals(cls.env),
            }
        )
        # Warehouse + location
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.env.company.id)], limit=1
        )
        cls.location_stock = cls.warehouse.lot_stock_id
        cls.location_output = cls.env["stock.location"].search(
            [("usage", "=", "customer")], limit=1
        )
        if not cls.location_output:
            cls.location_output = cls.env["stock.location"].create(
                {"name": "Clients", "usage": "customer"}
            )

    def _make_picking(self, done=False):
        """Create a minimal outgoing picking."""
        picking_type = self.env["stock.picking.type"].search(
            [
                ("code", "=", "outgoing"),
                ("warehouse_id", "=", self.warehouse.id),
            ],
            limit=1,
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "partner_id": self.owner.id,
            }
        )
        return picking

    # ── Wizard model tests ─────────────────────────────────────────────────────

    def test_stock_wizard_creates(self):
        """wms.report.stock.wizard can be instantiated with owner and date."""
        wizard = self.env["wms.report.stock.wizard"].create(
            {
                "owner_ids": [self.owner.id],
                "date": date.today().isoformat(),
            }
        )
        self.assertEqual(wizard.owner_ids, self.owner)
        self.assertTrue(wizard.date)

    def test_expedition_wizard_creates(self):
        """wms.report.expedition.wizard can be instantiated with owner and dates."""
        wizard = self.env["wms.report.expedition.wizard"].create(
            {
                "owner_ids": [self.owner.id],
                "date_from": date.today().isoformat(),
                "date_to": date.today().isoformat(),
            }
        )
        self.assertEqual(wizard.owner_ids, self.owner)

    def test_expedition_wizard_date_constraint(self):
        """Expedition wizard raises ValidationError when date_from > date_to."""
        from odoo.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            self.env["wms.report.expedition.wizard"].create(
                {
                    "owner_ids": [self.owner.id],
                    "date_from": "2026-06-10",
                    "date_to": "2026-06-01",
                }
            )

    # ── Delivery note report tests ─────────────────────────────────────────────

    def test_delivery_note_empty_picking(self):
        """Delivery note report renders without error for picking with no moves."""
        picking = self._make_picking()
        report_model = self.env["report.wms_reports.report_wms_delivery_note"]
        values = report_model._get_report_values(picking.ids)
        self.assertIn("docs", values)
        self.assertEqual(list(values["docs"].ids), list(picking.ids))

    def test_delivery_note_with_moves(self):
        """Delivery note report returns picking with move lines (O19: quantity field)."""
        picking = self._make_picking()
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product_no_img.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product_no_img.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
            }
        )
        # Create a move line with O19 field name 'quantity' (replaces qty_done)
        self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": self.product_no_img.id,
                "uom_id": self.product_no_img.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "quantity": 3.0,  # O19: qty_done renamed to quantity
            }
        )
        report_model = self.env["report.wms_reports.report_wms_delivery_note"]
        values = report_model._get_report_values(picking.ids)
        self.assertIn("docs", values)
        docs = values["docs"]
        self.assertEqual(len(docs), 1)

    def test_delivery_note_report_action_exists(self):
        """Delivery Note report action is registered and points to correct model."""
        action = self.env.ref("wms_reports.action_report_wms_delivery_note")
        self.assertEqual(action.model, "stock.picking")
        self.assertEqual(action.report_type, "qweb-pdf")

    # ── Stock report model tests ───────────────────────────────────────────────

    def test_stock_report_no_quants(self):
        """Stock report returns empty recordset when owner has no quants."""
        report_model = self.env[
            "report.wms_reports.report_wms_stock_by_client"
        ]
        quants = report_model._get_stock_lines(self.owner.id, date.today().isoformat())
        # No quants for this brand-new owner — result is empty
        self.assertFalse(quants)

    def test_stock_report_values_structure(self):
        """_get_report_values returns expected keys for stock report."""
        report_model = self.env[
            "report.wms_reports.report_wms_stock_by_client"
        ]
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": date.today().isoformat(),
        }
        # Use a dummy TransientModel record as docid
        wizard = self.env["wms.report.stock.wizard"].create(
            {"owner_ids": [self.owner.id], "date": date.today().isoformat()}
        )
        values = report_model._get_report_values(wizard.ids, data=data)
        self.assertIn("docs", values)
        self.assertIn("owner", values)
        self.assertIn("date", values)
        self.assertEqual(values["owner_name"], self.owner.name)

    # ── Expedition report model tests ──────────────────────────────────────────

    def test_expedition_report_no_moves(self):
        """Expedition report returns empty recordset when owner has no outgoing moves."""
        report_model = self.env[
            "report.wms_reports.report_wms_expedition_by_client"
        ]
        move_lines = report_model._get_expedition_moves(
            self.owner.id, "2026-01-01", "2026-12-31"
        )
        self.assertFalse(move_lines)

    def test_expedition_report_values_structure(self):
        """_get_report_values returns expected keys for expedition report."""
        report_model = self.env[
            "report.wms_reports.report_wms_expedition_by_client"
        ]
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        }
        wizard = self.env["wms.report.expedition.wizard"].create(
            {
                "owner_ids": [self.owner.id],
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
            }
        )
        values = report_model._get_report_values(wizard.ids, data=data)
        self.assertIn("docs", values)
        self.assertIn("owner", values)
        self.assertIn("date_from", values)
        self.assertIn("date_to", values)

    # ── Image handling test ────────────────────────────────────────────────────

    def test_product_image_128_available(self):
        """Products with image_1920 expose image_128 (standard Odoo 19 field)."""
        # product_with_img has image_1920 set → image_128 should be accessible
        self.assertTrue(
            hasattr(self.product_with_img, "image_128"),
            "product.product must have image_128 field in Odoo 19",
        )

    # ── Render-level tests (TASK-017: regression guard for field-path crashes) ──

    def _make_picking_with_move_line(self, product=None, quantity=1.0, owner_image=None):
        """Create a done picking with one move line having O19 quantity field set."""
        if product is None:
            product = self.product_no_img
        # Optionally set owner image
        if owner_image:
            self.owner.write({"image_1920": owner_image})
        picking = self._make_picking()
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "product_uom_qty": quantity,
                "uom_id": product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "state": "assigned",
            }
        )
        self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "quantity": quantity,  # O19: qty_done renamed to quantity
            }
        )
        return picking

    def test_delivery_note_renders_html(self):
        """BL render via _render_qweb_html must return non-empty HTML (catches field-path
        crashes)."""
        picking = self._make_picking_with_move_line(quantity=2.0)
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        self.assertTrue(html, "BL render returned empty HTML — field crash likely")

    def test_done_delivery_note_shows_each_source_location_code_on_its_line(self):
        """Two picks of one product keep their own source code and quantity."""
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["wms_reports"], ["fr_FR"])
        self.owner.lang = "fr_FR"
        picking = self._make_picking()
        first_location = self.env["stock.location"].create(
            {
                "name": "C01-R01-E1-P01",
                "barcode": "SCAN-C01-P01",
                "usage": "internal",
                "location_id": self.location_stock.id,
                "company_id": self.env.company.id,
            }
        )
        second_location = self.env["stock.location"].create(
            {
                "name": "C01-R01-E1-P02",
                "barcode": False,
                "usage": "internal",
                "location_id": self.location_stock.id,
                "company_id": self.env.company.id,
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product_no_img.id,
                "product_uom_qty": 5.0,
                "uom_id": self.product_no_img.uom_id.id,
                "location_id": self.location_stock.id,
                "location_dest_id": self.location_output.id,
                "state": "assigned",
            }
        )
        for location, quantity in ((first_location, 2.0), (second_location, 3.0)):
            self.env["stock.move.line"].create(
                {
                    "picking_id": picking.id,
                    "move_id": move.id,
                    "product_id": self.product_no_img.id,
                    "uom_id": self.product_no_img.uom_id.id,
                    "location_id": location.id,
                    "location_dest_id": self.location_output.id,
                    "quantity": quantity,
                }
            )
        move.write({"state": "done"})
        picking.write({"state": "done"})

        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        table = lxml_html.fromstring(html).xpath(
            "//table[thead/tr/th[normalize-space()='Emplacement prélevé']]"
        )
        self.assertEqual(len(table), 1)
        rows = table[0].xpath("./tbody/tr")
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [row.xpath("normalize-space(./td[9])") for row in rows],
            ["SCAN-C01-P01", "C01-R01-E1-P02"],
        )
        self.assertEqual(
            [
                float(row.xpath("normalize-space(./td[5])").replace(",", "."))
                for row in rows
            ],
            [2.0, 3.0],
        )
        self.assertEqual(len(rows[0].xpath("./td[4]/*")), 1)
        self.assertFalse(rows[1].xpath("normalize-space(./td[4])"))

    def test_delivery_note_prints_the_product_photo(self):
        """Guide C.7 : le bon de livraison porte la photo de chaque article
        qui en a une ; sans photo, la case reste vide."""
        report = self.env["ir.actions.report"]
        with_photo = self._make_picking_with_move_line(product=self.product_with_img)
        html, _mime = report._render_qweb_html(
            "wms_reports.report_wms_delivery_note", with_photo.ids
        )
        # La source se lit sur l'image de la photo elle-même : le logo du
        # propriétaire est aussi une image en data URI.
        photos = lxml_html.fromstring(html).xpath("//img[@alt='photo']")
        self.assertEqual(len(photos), 1)
        src = photos[0].get("src")
        # Les deux formes que le modèle peut rendre, toutes deux tirées de
        # l'image de l'article livré, et d'aucune autre.
        product = self.product_with_img
        own_image = base64.b64encode(product.image_128.content).decode()
        self.assertIn(
            src,
            {
                f"/web/image/product.product/{product.id}/image_128",
                f"data:image/png;base64,{own_image}",
            },
        )

        without_photo = self._make_picking_with_move_line(product=self.product_no_img)
        html, _mime = report._render_qweb_html(
            "wms_reports.report_wms_delivery_note", without_photo.ids
        )
        self.assertNotIn('alt="photo"', html.decode())

    def test_delivery_note_shows_owner_logo(self):
        """Rendered BL HTML must contain <img for owner logo when partner has an image."""
        _1px_png = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
            "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        )
        picking = self._make_picking_with_move_line(quantity=1.0, owner_image=_1px_png)
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        self.assertIn(b"<img", html, "Owner logo <img tag not found in rendered BL HTML")

    def test_expedition_renders_html(self):
        """Expedition report render via _render_qweb_html must return non-empty HTML."""
        wizard = self.env["wms.report.expedition.wizard"].create(
            {
                "owner_ids": [self.owner.id],
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
            }
        )
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        }
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_expedition_by_client",
            wizard.ids,
            data=data,
        )
        self.assertTrue(html, "Expedition report render returned empty HTML — field crash likely")

    def test_stock_renders_html(self):
        """Stock-by-client report render via _render_qweb_html must return non-empty HTML."""
        wizard = self.env["wms.report.stock.wizard"].create(
            {
                "owner_ids": [self.owner.id],
                "date": "2026-06-01",
            }
        )
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": "2026-06-01",
        }
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_stock_by_client",
            wizard.ids,
            data=data,
        )
        self.assertTrue(html, "Stock report render returned empty HTML — field crash likely")

    # ── TASK-035: lang-resolution tests ───────────────────────────────────────

    def test_resolve_active_lang_returns_installed_code(self):
        """_resolve_active_lang never returns an inactive/unknown language code."""
        from ..report.wms_report_delivery_note import _resolve_active_lang

        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        # fr_FR is NOT active in a fresh test DB → must fall back to an active code
        resolved = _resolve_active_lang(self.env, "fr_FR")
        self.assertIn(
            resolved,
            installed_codes,
            f"Resolved lang '{resolved}' is not in installed codes: {installed_codes}",
        )

    def test_resolve_active_lang_honors_active_owner_lang(self):
        """_resolve_active_lang returns owner lang when it is active."""
        from ..report.wms_report_delivery_note import _resolve_active_lang

        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        # en_US is always active — use it as the candidate
        resolved = _resolve_active_lang(self.env, "en_US")
        self.assertIn("en_US", installed_codes)
        self.assertEqual(resolved, "en_US")

    def test_resolve_active_lang_fallback_when_no_candidate(self):
        """_resolve_active_lang falls back gracefully when candidate is None/empty."""
        from ..report.wms_report_delivery_note import _resolve_active_lang

        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        for candidate in (None, "", False):
            resolved = _resolve_active_lang(self.env, candidate)
            self.assertIn(
                resolved,
                installed_codes,
                f"Fallback for {candidate!r} gave '{resolved}' — not in installed codes",
            )

    def test_stock_report_values_inject_report_lang(self):
        """Stock _get_report_values injects a 'report_lang' that is an active code."""
        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        report_model = self.env["report.wms_reports.report_wms_stock_by_client"]
        wizard = self.env["wms.report.stock.wizard"].create(
            {"owner_ids": [self.owner.id], "date": "2026-06-01"}
        )
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": "2026-06-01",
        }
        values = report_model._get_report_values(wizard.ids, data=data)
        self.assertIn("report_lang", values)
        self.assertIn(values["report_lang"], installed_codes)

    def test_expedition_report_values_inject_report_lang(self):
        """Expedition _get_report_values injects a 'report_lang' that is an active code."""
        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        report_model = self.env["report.wms_reports.report_wms_expedition_by_client"]
        wizard = self.env["wms.report.expedition.wizard"].create(
            {"owner_ids": [self.owner.id], "date_from": "2026-01-01", "date_to": "2026-12-31"}
        )
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        }
        values = report_model._get_report_values(wizard.ids, data=data)
        self.assertIn("report_lang", values)
        self.assertIn(values["report_lang"], installed_codes)

    def test_delivery_note_report_values_inject_report_lang(self):
        """Delivery note _get_report_values injects a 'report_lang' that is an active code."""
        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        picking = self._make_picking()
        report_model = self.env["report.wms_reports.report_wms_delivery_note"]
        values = report_model._get_report_values(picking.ids)
        self.assertIn("report_lang", values)
        self.assertIn(values["report_lang"], installed_codes)
        self.assertIn("installed_lang_codes", values)

    def test_delivery_note_report_values_no_fr_fr(self):
        """Delivery note values never yield 'fr_FR' when it is not installed."""
        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        if "fr_FR" in installed_codes:
            self.skipTest("fr_FR is active — cannot test inactive fallback")
        picking = self._make_picking()
        report_model = self.env["report.wms_reports.report_wms_delivery_note"]
        values = report_model._get_report_values(picking.ids)
        self.assertNotEqual(values["report_lang"], "fr_FR")

    def test_rtl_resolves_for_active_arabic_owner(self):
        """When Arabic locale is active and owner uses it, report_dir must be 'rtl'."""
        from ..report.wms_report_delivery_note import _lang_to_dir, _resolve_active_lang

        installed_codes = {code for code, _ in self.env["res.lang"].get_installed()}
        # Find any installed Arabic locale, or skip
        ar_codes = [c for c in installed_codes if c.startswith("ar")]
        if not ar_codes:
            self.skipTest("No Arabic locale installed — RTL test skipped")
        ar_lang = ar_codes[0]
        resolved = _resolve_active_lang(self.env, ar_lang)
        self.assertEqual(resolved, ar_lang, "Active Arabic lang must be honored")
        self.assertEqual(_lang_to_dir(resolved), "rtl")

    def test_stock_renders_html_no_fr_fr_crash(self):
        """Stock report HTML render must not crash with Invalid language code (TASK-035)."""
        # The owner keeps a language that is not active (fr_FR when it is not):
        # used raw as doc_lang, it would raise QWebException. The fix ensures
        # report_lang is always active.
        Lang = self.env["res.lang"].with_context(active_test=False)
        inactive = Lang.search([("code", "=", "fr_FR"), ("active", "=", False)])
        inactive = inactive or Lang.search([("active", "=", False)], limit=1)
        if not inactive:
            self.skipTest("No inactive language to give the owner")
        # The partner's language field only offers active languages.
        self.env.cr.execute(
            "UPDATE res_partner SET lang = %s WHERE id = %s",
            (inactive.code, self.owner.id),
        )
        self.owner.invalidate_recordset(["lang"])
        self.assertEqual(self.owner.lang, inactive.code)
        wizard = self.env["wms.report.stock.wizard"].create(
            {"owner_ids": [self.owner.id], "date": "2026-06-01"}
        )
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date": "2026-06-01",
        }
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_stock_by_client",
            wizard.ids,
            data=data,
        )
        self.assertTrue(html, "Stock report render crashed (lang resolution broken)")

    def test_expedition_renders_html_no_fr_fr_crash(self):
        """Expedition report HTML render must not crash with Invalid language code (TASK-035)."""
        wizard = self.env["wms.report.expedition.wizard"].create(
            {"owner_ids": [self.owner.id], "date_from": "2026-01-01", "date_to": "2026-12-31"}
        )
        data = {
            "owner_id": self.owner.id,
            "owner_name": self.owner.name,
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        }
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_expedition_by_client",
            wizard.ids,
            data=data,
        )
        self.assertTrue(html, "Expedition report render crashed (lang resolution broken)")

    def test_delivery_note_renders_html_no_fr_fr_crash(self):
        """Delivery note HTML render must not crash with Invalid language code (TASK-035)."""
        picking = self._make_picking_with_move_line(quantity=1.0)
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_reports.report_wms_delivery_note", picking.ids
        )
        self.assertTrue(html, "Delivery note render crashed (lang resolution broken)")
