# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""« Valider le contrôle » et « Rouvrir le contrôle » sur la fiche mobile.

Tâche 584, suite de la 582 : le contrôleur termine son constat au terminal ;
la fiche mobile offre donc les deux boutons de la fiche de bureau, avec les
mêmes groupes et la même visibilité, et montre comme elle qui a validé et
quand. Une fiche dont les lignes sont figées pour l'utilisateur n'écoute plus
le lecteur : le scan ouvrirait une ligne que le serveur refuserait
d'enregistrer. Aucune règle serveur nouvelle : les refus restent ceux de
``action_validate_control``, ``action_reopen_control`` et
``_check_lines_editable``.
"""

from lxml import etree

from odoo.tests import TransactionCase, tagged

DESKTOP = "wms_reception_control.wms_reception_control_form"
MOBILE = "wms_reception_control.wms_reception_control_mobile_form"
ACTIONS = ("action_validate_control", "action_reopen_control")


@tagged("post_install", "-at_install")
class TestMobileControlValidation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier fiche mobile",
                "login": "magasinier.fiche.mobile",
                "group_ids": [(6, 0, cls.env.ref("stock.group_stock_user").ids)],
            }
        )
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Responsable fiche mobile",
                "login": "responsable.fiche.mobile",
                "group_ids": [(6, 0, cls.env.ref("stock.group_stock_manager").ids)],
            }
        )

    def _arch(self, xmlid, user, lang=None):
        model = self.env["wms.reception.control"].with_user(user)
        if lang:
            model = model.with_context(lang=lang)
        view = self.env.ref(xmlid)
        return etree.fromstring(model.get_view(view.id, "form")["arch"])

    def _buttons(self, arch):
        """Les boutons de validation de l'en-tête, comme le client les reçoit :
        ceux d'un groupe que l'utilisateur n'a pas sont déjà retirés."""
        return {
            node.get("name"): (node.get("type"), node.get("invisible"))
            for node in arch.xpath("//header/button")
            if node.get("name") in ACTIONS
        }

    def test_the_mobile_sheet_offers_the_desktop_buttons_to_the_same_users(self):
        for user, expected in (
            (self.picker, {"action_validate_control"}),
            (self.manager, set(ACTIONS)),
        ):
            desktop = self._buttons(self._arch(DESKTOP, user))
            mobile = self._buttons(self._arch(MOBILE, user))
            self.assertEqual(set(desktop), expected, user.login)
            self.assertEqual(mobile, desktop, user.login)

    def test_the_mobile_buttons_read_in_french_as_on_the_desk(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_reception_control"], ["fr_FR"], overwrite=True
        )
        labels = {
            node.get("name"): node.get("string")
            for node in self._arch(MOBILE, self.manager, "fr_FR").xpath(
                "//header/button"
            )
        }
        self.assertEqual(labels.get("action_validate_control"), "Valider le contrôle")
        self.assertEqual(labels.get("action_reopen_control"), "Rouvrir le contrôle")

    def test_the_mobile_sheet_shows_who_validated_as_on_the_desk(self):
        for xmlid in (DESKTOP, MOBILE):
            arch = self._arch(xmlid, self.picker)
            for name in ("control_validated_by", "control_validated_date"):
                nodes = arch.xpath("//sheet//field[@name='%s']" % name)
                self.assertTrue(nodes, "%s: %s" % (xmlid, name))
                self.assertEqual(
                    nodes[0].get("invisible"), "not control_validated_date", xmlid
                )
                self.assertEqual(nodes[0].get("readonly"), "1", xmlid)

    def test_a_locked_mobile_sheet_neither_edits_nor_scans_its_lines(self):
        arch = self._arch(MOBILE, self.picker)
        [lines] = arch.xpath("//sheet/field[@name='line_ids']")
        self.assertEqual(lines.get("readonly"), "state == 'validated' or lines_locked")
        [widget] = arch.xpath("//widget[@name='wms_reception_pallet_scan']")
        self.assertEqual(
            widget.get("invisible"), lines.get("readonly"),
            "the scanner listens exactly while the lines can be edited",
        )
