# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

"""La suggestion d'emplacement doit être atteignable depuis l'interface.

Le bouton « Suggérer » et les trois rangs de proposition vivent sur le
formulaire *autonome* de la ligne de contrôle
(``wms_reception_control_line_form``), jamais sur une copie imbriquée dans
le x2many. Les deux listes ``line_ids`` sont ``editable="bottom"`` : sur une
liste editable, ``open_form_view`` ouvre toujours la vue enregistrée du
modèle (``views: [[false, "form"]]``), jamais l'arch d'un ``<form>``
imbriqué à côté d'elle — constaté dans le client web 19
(``x2many_field.js`` : ``canOpenRecord`` est faux quand ``editable="bottom"``,
et ``switchToForm()`` ne connaît que la vue autonome du modèle). TASK-032 a
retiré la copie imbriquée, morte, de l'écran mobile ; ce test ne cherche
donc plus les boutons dans l'arch des fiches — seulement les deux conditions
qui rendent le formulaire autonome atteignable (``editable`` +
``open_form_view``), et sur ce formulaire autonome lui-même, que le bouton
et les trois rangs y sont bien présents.

Le test sur ``carton_qty`` garde la colonne visible sur les deux écrans :
``wms.pallet`` impose au moins un carton, et masquée, l'opérateur remplit
tout ce qu'il voit pour buter sur une contrainte qu'aucun champ visible ne
permet de corriger.
"""

from lxml import etree

from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestSuggestionReachable(TransactionCase):
    """FLOW-038 : le parcours de contrôle mène réellement à la proposition."""

    def _line_list(self, xmlid):
        """Arch assemblée de la vue, et la ``<list>`` de ses lignes."""
        view = self.env.ref(xmlid)
        arch = etree.fromstring(
            self.env["wms.reception.control"].get_view(view.id, "form")["arch"]
        )
        lists = arch.xpath("//field[@name='line_ids']//list")
        self.assertTrue(
            lists, "la vue %s doit porter une liste de lignes de contrôle" % xmlid
        )
        return arch, lists[0]

    def _assert_opens_the_standalone_line_form(self, xmlid):
        """``editable="bottom"`` + ``open_form_view="1"`` : les deux seules
        conditions qui rendent le formulaire autonome de la ligne
        atteignable — jamais une copie imbriquée, qu'aucune de ces deux
        listes ne porte plus."""
        _, line_list = self._line_list(xmlid)
        self.assertEqual(
            line_list.get("editable"),
            "bottom",
            "l'édition en ligne reste le comportement voulu",
        )
        self.assertTrue(
            line_list.get("open_form_view"),
            "sans open_form_view, le formulaire autonome de la ligne — donc "
            "le bouton « Suggérer » — est inatteignable dans %s" % xmlid,
        )

    def test_the_desktop_sheet_opens_the_line_form(self):
        self._assert_opens_the_standalone_line_form(
            "wms_reception_control.wms_reception_control_form"
        )

    def test_the_mobile_sheet_opens_the_line_form(self):
        self._assert_opens_the_standalone_line_form(
            "wms_reception_control.wms_reception_control_mobile_form"
        )

    def test_the_carton_column_is_not_hidden_behind_the_optional_menu(self):
        """``wms.pallet`` impose au moins un carton : le champ doit se voir,
        sur les deux écrans."""
        for xmlid in (
            "wms_reception_control.wms_reception_control_form",
            "wms_reception_control.wms_reception_control_mobile_form",
        ):
            _, line_list = self._line_list(xmlid)
            fields = line_list.xpath("./field[@name='carton_qty']")
            self.assertTrue(
                fields, "%s doit porter la colonne Cartons" % xmlid
            )
            self.assertNotEqual(
                fields[0].get("optional"),
                "hide",
                "masquée sur %s, la colonne laisse l'opérateur buter sur "
                "« Une palette doit contenir au moins un carton » sans "
                "champ pour la corriger" % xmlid,
            )

    def test_the_form_the_operator_actually_gets_carries_the_button(self):
        """Le `<form>` inline d'un x2many n'est pas une vue enregistrée.

        Quand ``open_form_view`` ouvre la ligne en pleine page, Odoo cherche
        une vue du modèle ``wms.reception.control.line`` — la vue autonome
        ``wms_reception_control_line_form``, sur les deux écrans, jamais une
        copie imbriquée (TASK-032 a retiré celle, morte, de l'écran mobile ;
        celle du bureau n'a jamais été le chemin réel non plus, voir la
        docstring du module). C'est ce formulaire servi par le modèle, et
        lui seul, que ce test garde.
        """
        arch = etree.fromstring(
            self.env["wms.reception.control.line"].get_view(view_type="form")["arch"]
        )
        self.assertTrue(
            arch.xpath("//button[@name='action_suggest_location']"),
            "le formulaire de ligne servi par le modèle doit porter « Suggérer »",
        )
        for rank in (1, 2, 3):
            self.assertTrue(
                arch.xpath(
                    "//button[@name='action_choose_suggestion_%d']" % rank
                ),
                "le rang %d doit être choisissable sur le formulaire servi" % rank,
            )
        self.assertTrue(
            arch.xpath("//field[@name='validated_location_id']"),
            "l'emplacement validé se saisit sur ce formulaire",
        )
