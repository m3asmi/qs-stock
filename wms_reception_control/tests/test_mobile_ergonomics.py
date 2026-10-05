# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

"""Ergonomie de l'écran mobile de contrôle réception (TASK-032).

La liste des palettes affichait sept colonnes toujours visibles — trop pour
un terminal de poche. Seules quatre restent en clair : Palette, Cartons, DLC
et Statut, celles qui disent en un regard « quoi » et « conforme ou pas ».
Article, Lot et Emplacement basculent derrière le sélecteur de colonnes
optionnelles.

L'action mobile, elle, ne doit plus proposer de fiche déjà validée :
l'opérateur au terminal ne traite que ce qui reste à contrôler.
"""

from lxml import etree

from odoo.tests.common import TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install")
class TestMobileErgonomics(TransactionCase):
    def _mobile_list(self):
        view = self.env.ref("wms_reception_control.wms_reception_control_mobile_form")
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(view.id, "form")["arch"]
        )
        lists = arch.xpath("//field[@name='line_ids']/list")
        self.assertTrue(lists, "la vue mobile doit porter une liste de lignes")
        return lists[0]

    def test_the_four_essential_columns_stay_always_visible(self):
        """Palette, Cartons, DLC, Statut : jamais derrière le menu optionnel."""
        line_list = self._mobile_list()
        for name in ("pallet_id", "carton_qty", "expiry_date", "line_status"):
            fields = line_list.xpath("./field[@name='%s']" % name)
            self.assertTrue(fields, "colonne %s absente de la liste mobile" % name)
            self.assertNotEqual(
                fields[0].get("optional"),
                "hide",
                "%s doit rester toujours visible sur l'écran mobile" % name,
            )

    def test_the_other_columns_are_hidden_behind_the_optional_menu(self):
        """Article, Lot, Emplacement : disponibles, mais plus imposés."""
        line_list = self._mobile_list()
        for name in ("product_id", "lot_id", "validated_location_id"):
            fields = line_list.xpath("./field[@name='%s']" % name)
            self.assertTrue(fields, "colonne %s absente de la liste mobile" % name)
            self.assertEqual(
                fields[0].get("optional"),
                "hide",
                "%s doit être optionnelle sur l'écran mobile, pas imposée" % name,
            )

    def test_the_mobile_action_excludes_validated_controls(self):
        """Une fiche déjà validée n'a plus sa place sur l'écran terrain."""
        action = self.env.ref("wms_reception_control.wms_reception_control_mobile_action")
        domain = safe_eval(action.domain or "[]")
        self.assertIn(
            ("state", "!=", "validated"),
            [tuple(cond) for cond in domain],
            "l'action mobile doit exclure les contrôles à l'état 'validated'",
        )

    def test_the_mobile_action_name_is_sentence_case(self):
        action = self.env.ref("wms_reception_control.wms_reception_control_mobile_action")
        self.assertEqual(action.name, "Mobile reception controls")
