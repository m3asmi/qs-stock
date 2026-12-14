# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La finance lit les demandes de sortie sans en voir les boutons d'opération.

Recette client D.10 du 06/11/2026 : « Proposer les palettes », « Générer le bon
de sortie » et « Annuler » s'affichaient à la finance, qui n'a que la lecture
sur la demande et ses lignes ; chaque clic finissait en erreur d'accès.
"""
from lxml import etree

from odoo.tests.common import TransactionCase, new_test_user, tagged

OPERATIONS = {
    "action_open_import_wizard",
    "action_download_import_sample",
    "action_propose_pallets",
    "action_generate_picking_and_open",
    "action_cancel",
}


@tagged("post_install", "-at_install")
class TestFinanceHeaderButtons(TransactionCase):
    def _header_buttons(self, user):
        arch = (
            self.env["wms.outbound.request"]
            .with_user(user)
            .get_view(view_type="form")["arch"]
        )
        return {
            button.get("name")
            for button in etree.fromstring(arch).xpath("//header/button")
        }

    def test_finance_sees_no_operation_button(self):
        finance = new_test_user(
            self.env, "finance_466", groups="base.group_user,wms_security.group_finance"
        )
        self.assertFalse(OPERATIONS & self._header_buttons(finance))

    def test_logistics_manager_keeps_the_operation_buttons(self):
        # Le groupe réel, pas stock.group_stock_user posé à la main : le
        # responsable logistique doit garder ce que la finance perd.
        manager = new_test_user(
            self.env,
            "logistics_manager_466",
            groups="base.group_user,wms_security.group_responsable_logistique",
        )
        self.assertEqual(OPERATIONS & self._header_buttons(manager), OPERATIONS)
