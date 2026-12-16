# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La liste « Stock client sans propriétaire » vide le dit en clair.

Recette client D.6 du 06/11/2026 : vide, elle s'affichait en données d'exemple,
huit fausses lignes, sans message, alors que toute ligne y est une anomalie.
"""
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestOwnerGapsEmptyHelp(TransactionCase):
    def test_action_carries_its_empty_list_message(self):
        action = self.env["stock.quant"].action_open_client_zone_owner_gaps()
        self.assertEqual(action["res_model"], "stock.quant")
        self.assertIn("Aucun stock client sans propriétaire", action["help"])
        self.assertIn("o_view_nocontent_smiling_face", action["help"])

    def test_empty_list_shows_no_sample_rows(self):
        """Le client web tire le mode exemple du seul attribut sample de la
        vue (web/static/src/views/view.js) : la liste ouverte n'en a pas."""
        action = self.env["stock.quant"].action_open_client_zone_owner_gaps()
        (list_view_id,) = [vid for vid, kind in action["views"] if kind == "list"]
        arch = self.env["stock.quant"].get_view(list_view_id, "list")["arch"]
        self.assertNotIn("sample=", arch)
