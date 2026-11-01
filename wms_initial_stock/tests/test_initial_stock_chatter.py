# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un import de stock initial se retrouve par sa recherche, et sa
confirmation reste tracée dans son fil de discussion."""

from lxml import etree

from odoo.tests import tagged

from .common import HEADER, InitialStockCase


@tagged("-at_install", "post_install")
class TestInitialStockChatter(InitialStockCase):
    def test_confirmation_is_recorded_in_the_import_chatter(self):
        arch = self.env["wms.initial.stock.import"].get_views([(False, "form")])
        self.assertIn("<chatter", arch["views"]["form"]["arch"])
        record = self._import([HEADER, self._row(lot="LOT-A", pallet_ref="CP-A")])
        self.assertEqual(record.state, "analyzed")
        # Le suivi d'Odoo ne trace pas un enregistrement créé dans la même
        # transaction : la « requête » d'import se termine par son précommit.
        self.env.flush_all()
        self.env.cr.flush()
        record.action_confirm()
        self.env.flush_all()
        self.env.cr.flush()
        tracked = self.env["mail.message"].search(
            [
                ("model", "=", "wms.initial.stock.import"),
                ("res_id", "=", record.id),
                ("body", "ilike", "Confirmed"),
            ]
        )
        self.assertEqual(len(tracked), 1)
        self.assertEqual(tracked.author_id, self.manager.partner_id)

    def test_imports_are_searched_by_state_and_by_importer(self):
        arch = self.env["wms.initial.stock.import"].get_views([(False, "search")])
        search = etree.fromstring(arch["views"]["search"]["arch"])
        names = set(search.xpath("//filter/@name"))
        self.assertLessEqual(
            {
                "filter_draft",
                "filter_analyzed",
                "filter_confirmed",
                "group_state",
                "group_user",
            },
            names,
        )
        grouped = search.xpath("//filter[@name='group_state']/@context")
        self.assertEqual(grouped, ["{'group_by': 'state'}"])
