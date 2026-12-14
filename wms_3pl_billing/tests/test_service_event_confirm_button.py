# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""« Confirmer » ne s'affiche que sur une prestation qu'on peut confirmer.

Recette client D.4 du 06/11/2026 : sur une ligne écartée, le bouton restait
affiché alors que le serveur refuse de confirmer une ligne écartée.
"""
from lxml import etree

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install")
class TestServiceEventConfirmButton(TransactionCase):
    def _confirm_shown(self, state):
        arch = self.env["wms.service.event"].get_view(view_type="form")["arch"]
        (button,) = etree.fromstring(arch).xpath(
            "//header/button[@name='action_confirm']"
        )
        condition = button.get("invisible")
        return not (condition and safe_eval(condition, {"state": state}))

    def test_confirm_shown_only_where_the_server_accepts_it(self):
        self.assertTrue(self._confirm_shown("proposed"))
        self.assertFalse(self._confirm_shown("confirmed"))
        self.assertFalse(self._confirm_shown("discarded"))

    def test_server_still_refuses_a_discarded_line(self):
        event = self.env["wms.service.event"].new({"state": "discarded"})
        with self.assertRaises(UserError):
            event.action_confirm()
