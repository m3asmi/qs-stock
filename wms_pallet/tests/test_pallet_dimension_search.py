# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un format de palette archivé se retrouve depuis la recherche."""

import ast

from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPalletDimensionSearch(TransactionCase):
    def test_archived_formats_are_found_from_the_search(self):
        arch = self.env["wms.pallet.dimension"].get_views([(False, "search")])
        search = etree.fromstring(arch["views"]["search"]["arch"])
        archived = search.xpath("//filter[@name='inactive']")
        self.assertEqual(len(archived), 1)
        dimension = self.env["wms.pallet.dimension"].create(
            {"name": "Format archivé", "length_mm": 1, "width_mm": 1, "height_mm": 1}
        )
        dimension.action_archive()
        domain = ast.literal_eval(archived[0].get("domain"))
        found = self.env["wms.pallet.dimension"].with_context(active_test=False).search(domain)
        self.assertIn(dimension, found)
