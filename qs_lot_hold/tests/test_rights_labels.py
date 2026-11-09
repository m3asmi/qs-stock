# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestRightsLabels(TransactionCase):
    """The user form shows "privilege / group": a group names its level only."""

    def test_group_names_are_levels(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["qs_lot_hold"], ["fr_FR"])
        privilege = self.env.ref("qs_lot_hold.res_groups_privilege_lot_hold")
        self.assertEqual(privilege.name, "Lot hold")
        self.assertEqual(privilege.with_context(lang="fr_FR").name, "Blocage des lots")
        expected = {
            "qs_lot_hold.group_lot_hold": ("Hold", "Mettre en attente"),
            "qs_lot_hold.group_lot_release": ("Release", "Libérer"),
        }
        for xmlid, (english, french) in expected.items():
            group = self.env.ref(xmlid)
            self.assertEqual(group.name, english)
            self.assertEqual(group.with_context(lang="fr_FR").name, french)
