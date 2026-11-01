# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le motif d'une ligne rejetée s'affiche traduit, comme celui du listing :
le préfixe enregistré, que lisent les compteurs, ne paraît pas à l'écran."""

from lxml import etree

from odoo.tests import tagged

from .common import HEADER, InitialStockCase


@tagged("post_install", "-at_install")
class TestInitialStockRejectionFrench(InitialStockCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_reception_listing", "wms_initial_stock"], ["fr_FR"]
        )

    def test_the_reason_shows_its_category_not_its_code(self):
        record = self._import([HEADER, self._row(cartons=40, quantity=48)])
        line = self._line(record, 1)
        self.assertTrue(line.rejection_reason.startswith("inconsistent:"))
        detail = line.rejection_reason[len("inconsistent:"):].lstrip()
        french = line.with_context(lang="fr_FR").rejection_message
        self.assertEqual(french, "Incohérence : " + detail)
        self.assertNotIn("inconsistent:", french)
        self.assertEqual(
            line.with_context(lang="en_US").rejection_message, "Inconsistency: " + detail
        )

    def test_a_valid_line_has_no_message(self):
        record = self._import([HEADER, self._row()])
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid")
        self.assertFalse(line.rejection_message)

    def test_both_line_lists_show_the_translated_reason(self):
        form = self.env.ref("wms_initial_stock.wms_initial_stock_import_view_form")
        arch = etree.fromstring(
            self.env["wms.initial.stock.import"].get_view(form.id, "form")["arch"]
        )
        for page in ("rejected_lines", "lines"):
            columns = arch.xpath(f"//page[@name='{page}']//list/field/@name")
            self.assertIn("rejection_message", columns, page)
            self.assertNotIn("rejection_reason", columns, page)
