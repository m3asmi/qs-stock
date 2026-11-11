# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestRightsLabels(TransactionCase):
    """The user form shows "privilege / group": a group names its level only."""

    def test_group_name_is_level(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["qs_stock_inventory_variance"], ["fr_FR"]
        )
        group = self.env.ref("qs_stock_inventory_variance.group_inventory_variance_validator")
        self.assertEqual(group.name, "Validation")
        self.assertEqual(group.with_context(lang="fr_FR").name, "Validation")
