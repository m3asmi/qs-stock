# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAbcFieldOnForm(TransactionCase):
    def test_abc_class_sits_in_the_logistics_group(self):
        """The Operations group hides while no route is available (no
        purchase, no manufacturing): the ABC class must not live there."""
        arch = self.env["product.template"].get_view(view_type="form")["arch"]
        nodes = etree.fromstring(arch).xpath("//field[@name='abc_classification']")
        self.assertEqual(len(nodes), 1)
        groups = [
            ancestor.get("name")
            for ancestor in nodes[0].iterancestors("group")
            if ancestor.get("name")
        ]
        self.assertIn("group_lots_and_weight", groups)
        self.assertNotIn("operations", groups)
