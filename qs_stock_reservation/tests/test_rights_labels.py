# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestRightsLabels(TransactionCase):
    """The user form shows "privilege / group": a group names its level, not its privilege."""

    def test_group_name_is_level(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["qs_stock_reservation"], ["fr_FR"])
        group = self.env.ref("qs_stock_reservation.group_stock_commitment")
        self.assertEqual(group.name, "User")
        self.assertEqual(group.with_context(lang="fr_FR").name, "Utilisateur")
