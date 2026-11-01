# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les modèles d'étiquette se cherchent par client et par flux, archivés compris."""

from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestLabelTemplateSearch(TransactionCase):
    def test_templates_are_searched_by_client_flow_and_archive(self):
        arch = self.env["wms.label.template"].get_views([(False, "search")])
        search = etree.fromstring(arch["views"]["search"]["arch"])
        self.assertLessEqual(
            {"inactive", "group_partner", "group_flow_type"},
            set(search.xpath("//filter/@name")),
        )
        self.assertLessEqual(
            {"name", "partner_id", "onssa_category_code"},
            set(search.xpath("//field/@name")),
        )
