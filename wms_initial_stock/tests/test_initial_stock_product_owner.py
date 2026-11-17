# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""CDC v3 §12.1: two clients may use the same article reference.

A line of the initial stock file takes the article of its own client, else a
shared article, never the article of another client.
"""
from odoo.tests import tagged

from .common import HEADER, InitialStockCase


@tagged("post_install", "-at_install")
class TestInitialStockProductOwner(InitialStockCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_owner = cls.env["res.partner"].create(
            {"name": "Autre client reprise", "wms_client_code": "CLI-IS-B"}
        )
        # Sorted before the article of the first client: a lookup without the
        # line's client would take this one.
        cls.other_article = cls._storable(
            "Article 1 autre client", "ART-IS-OWN", wms_owner_id=cls.other_owner.id
        )
        cls.own_article = cls._storable(
            "Article 2 client reprise", "ART-IS-OWN", wms_owner_id=cls.owner.id
        )
        cls.other_only = cls._storable(
            "Article seulement autre client", "ART-IS-OTHER", wms_owner_id=cls.other_owner.id
        )

    def test_each_line_takes_the_article_of_its_client(self):
        record = self._import(
            [
                HEADER,
                self._row(article="ART-IS-OWN", lot=""),
                self._row(client="CLI-IS-B", article="ART-IS-OWN", lot="", location="ISP02"),
            ]
        )
        self.assertEqual(self._line(record, 1).product_id, self.own_article)
        self.assertEqual(self._line(record, 2).product_id, self.other_article)

    def test_shared_article_without_reference_is_never_taken(self):
        """Review round 13: in a 3PL company every article is used by its
        internal reference, even a shared one without company."""
        self.company.wms_3pl = True
        self._storable("Shared without reference", False, barcode="BC-IS-SHARED")
        record = self._import([HEADER, self._row(article="BC-IS-SHARED", lot="")])
        self.assertRejected(record, 1, "unknown_product:", "BC-IS-SHARED")

    def test_another_client_article_is_never_taken(self):
        record = self._import(
            [
                HEADER,
                self._row(client="CLI-IS-B", article="ART-IS-OTHER", lot=""),
                self._row(article="ART-IS-OTHER", lot="", location="ISP02"),
            ]
        )
        self.assertEqual(self._line(record, 1).product_id, self.other_only)
        self.assertRejected(record, 2, "unknown_product:", "ART-IS-OTHER")
