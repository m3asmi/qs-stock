# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Le fichier exemple de l'assistant d'import est atteignable et valide.

Un exemple qui ne s'importe pas trompe l'opérateur plus qu'une absence
d'exemple : le classeur livré est donc importé tel quel, sans aucun rejet.
"""

import base64

from lxml import etree

from odoo.service.model import call_kw
from odoo.tools import file_open

from .common import ReceptionListingCase

SAMPLE_URL = "/wms_reception_listing/static/sample/exemple_listing_reception.xlsx"


class TestImportSample(ReceptionListingCase):
    def test_wizard_links_the_sample(self):
        arch = self.env["wms.reception.listing.import"].get_view(view_type="form")[
            "arch"
        ]
        links = etree.fromstring(arch).xpath("//a[@href='%s']" % SAMPLE_URL)
        self.assertEqual(len(links), 1, "le lien vers l'exemple est dans le formulaire")
        self.assertTrue(links[0].get("download"))

    def test_sample_imports_without_rejection(self):
        for code, name in (("SARD-10", "Sardine"), ("CREV-05", "Crevette")):
            self.env["product.product"].create(
                {
                    "name": name,
                    "default_code": code,
                    "is_storable": True,
                    "wms_zone_category_id": self.category.id,
                }
            )
        with file_open(SAMPLE_URL.lstrip("/"), "rb") as sample:
            content = base64.b64encode(sample.read())
        listing = self._import(content, "exemple_listing_reception.xlsx")
        self.assertEqual(len(listing.line_ids), 3)
        self.assertEqual(
            listing.rejected_count, 0, listing.line_ids.mapped("rejection_reason")
        )

    def test_sample_button_next_to_import(self):
        arch = etree.fromstring(
            self.env["wms.reception.listing"].get_view(view_type="list")["arch"]
        )
        header = arch.xpath("//header")[0]
        self.assertTrue(header.xpath("button[@name='action_download_import_sample']"))
        action = self.env["wms.reception.listing"].action_download_import_sample()
        self.assertEqual(action["url"], SAMPLE_URL)

    def test_sample_button_through_the_web_client(self):
        """Le client web appelle un bouton avec les ids en premier argument
        (web/controllers/dataset.py call_button) : une méthode @api.model les
        recevait en argument positionnel et levait TypeError."""
        action = call_kw(
            self.env["wms.reception.listing"], "action_download_import_sample", [[]], {}
        )
        self.assertEqual(action["url"], SAMPLE_URL)

    def test_imported_file_is_downloadable(self):
        arch = etree.fromstring(
            self.env["wms.reception.listing"].get_view(view_type="form")["arch"]
        )
        field = arch.xpath("//field[@name='raw_file']")
        self.assertEqual(len(field), 1, "le fichier importé est dans le formulaire")
        self.assertEqual(field[0].get("filename"), "filename")
