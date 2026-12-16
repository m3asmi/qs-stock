# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La palette se lit en français : le bouton de sa réception aussi.

Recette client du 24 octobre 2026 (A.5) : le bouton s'appelait « Reception » en
français. Odoo traduit un bouton intelligent par son élément entier
(``<span class="o_stat_text">Reception</span>``) ; le catalogue ne portait que
le mot, qui ne s'appliquait donc pas.
"""
from lxml import etree

from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestFrenchLabels(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_reception_valuation"], ["fr_FR"]
        )

    def _arch(self, xmlid, view_type):
        pallets = self.env["wms.pallet"].with_context(lang="fr_FR")
        view = self.env.ref(xmlid)
        return etree.fromstring(
            pallets.get_view(view_id=view.id, view_type=view_type)["arch"]
        )

    def test_reception_button_in_french(self):
        arch = self._arch("wms_pallet.wms_pallet_view_form", "form")
        texts = arch.xpath(
            "//button[@name='action_view_reception']//span[@class='o_stat_text']/text()"
        )
        self.assertEqual(texts, ["Réception"])

    def test_reception_grouping_in_french(self):
        arch = self._arch("wms_pallet.wms_pallet_view_search", "search")
        self.assertEqual(
            arch.xpath("//filter[@name='group_picking']/@string"), ["Réception"]
        )
