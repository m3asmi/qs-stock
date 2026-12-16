# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStockMenusLang(TransactionCase):
    """Les menus « Jobs » et « Batch Transfers » d'Opérations viennent du module
    ``stock``, dont le français est vide : recette client du 05/11/2026, ils
    restaient en anglais. Ce module les traduit depuis son fr.po."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(["wms_security"], ["fr_FR"])

    def test_operations_menus_read_in_french(self):
        attendus = {
            "stock.menu_stock_jobs": "Tâches",
            "stock.stock_picking_batch_menu": "Transferts par lot",
        }
        for xmlid, nom in attendus.items():
            with self.subTest(menu=xmlid):
                menu = self.env.ref(xmlid).with_context(lang="fr_FR")
                self.assertEqual(menu.name, nom)
