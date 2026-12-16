# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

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

    def test_line_status_is_editable_on_both_line_forms(self):
        """Le contrôleur pose « Avec réserve » ou « Non conforme » sur la ligne :
        le statut s'édite dans le formulaire de ligne de la fiche et dans le
        formulaire autonome qu'ouvre l'écran mobile. Le widget « badge » n'est
        qu'un affichage, sans saisie (recette 20.0 du client)."""
        control_form = self.env.ref("wms_reception_control.wms_reception_control_form")
        line_form = self.env.ref("wms_reception_control.wms_reception_control_line_form")
        nested = etree.fromstring(
            self.env["wms.reception.control"].get_view(control_form.id, "form")["arch"]
        ).xpath("//field[@name='line_ids']/form//field[@name='line_status']")
        standalone = etree.fromstring(
            self.env["wms.reception.control.line"].get_view(line_form.id, "form")["arch"]
        ).xpath("//field[@name='line_status']")
        for label, fields in (("fiche", nested), ("ligne", standalone)):
            with self.subTest(form=label):
                self.assertTrue(fields, "statut absent du formulaire %s" % label)
                self.assertEqual(fields[0].get("widget"), "badges_selection")
                self.assertNotEqual(fields[0].get("readonly"), "1")

    def test_the_mobile_action_opens_cards_on_a_phone_and_the_list_on_a_desk(self):
        """Odoo ouvre la vue ``mobile_view_mode`` d'une action sur petit écran,
        sa première vue ailleurs (relevé client du 29 octobre 2026 à 412 px)."""
        action = self.env.ref("wms_reception_control.wms_reception_control_mobile_action")
        view_types = [view_type for _view_id, view_type in action.views]
        self.assertEqual(view_types[0], "list")
        self.assertIn("kanban", view_types)
        self.assertEqual(action.mobile_view_mode, "kanban")

    def test_the_mobile_sheet_lines_use_the_line_model_views(self):
        """Ni kanban ni formulaire imbriqués : au téléphone, les palettes sont
        les cartes de la vue kanban du modèle de ligne, et une carte touchée
        ouvre son formulaire autonome, celui du bouton « Suggérer »."""
        view = self.env.ref("wms_reception_control.wms_reception_control_mobile_form")
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(view.id, "form")["arch"]
        )
        self.assertFalse(
            arch.xpath("//field[@name='line_ids']/*[self::form or self::kanban]")
        )
        self.assertEqual(
            self.env["wms.reception.control.line"].get_view(view_type="form")["id"],
            self.env.ref("wms_reception_control.wms_reception_control_line_form").id,
        )
