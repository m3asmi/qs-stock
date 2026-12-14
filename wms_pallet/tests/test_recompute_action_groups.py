# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""« Recalculer les palettes entamées » n'est offert qu'à l'exploitation.

Recette client D.10 du 06/11/2026 : l'action s'affichait dans le menu Actions
d'une palette pour la finance, qui ne peut pas modifier les palettes, et
finissait en erreur d'accès.
"""
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestRecomputeActionGroups(TransactionCase):
    def _offered(self, user):
        bindings = (
            self.env["ir.actions.actions"].with_user(user).get_bindings("wms.pallet")
        )
        return {action["id"] for action in bindings.get("action", [])}

    def test_only_warehouse_users_are_offered_the_recompute(self):
        action = self.env.ref("wms_pallet.action_recompute_open_pallets")
        reader = new_test_user(self.env, "pallet_reader_466", groups="base.group_user")
        storekeeper = new_test_user(
            self.env, "pallet_storekeeper_466", groups="base.group_user,stock.group_stock_user"
        )
        self.assertNotIn(action.id, self._offered(reader))
        self.assertIn(action.id, self._offered(storekeeper))
