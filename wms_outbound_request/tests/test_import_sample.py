# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le fichier exemple de l'assistant d'import est atteignable et valide.

Un exemple qui ne s'importe pas trompe l'opérateur plus qu'une absence
d'exemple : le classeur livré est donc importé tel quel, sans aucun rejet.
"""

import base64

from lxml import etree

from odoo.service.model import call_kw
from odoo.tools import file_open

from .common import OutboundRequestCase

SAMPLE_URL = "/wms_outbound_request/static/sample/exemple_demande_sortie.xlsx"


class TestImportSample(OutboundRequestCase):
    def test_wizard_links_the_sample(self):
        arch = self.env["wms.outbound.request.import"].get_view(view_type="form")[
            "arch"
        ]
        links = etree.fromstring(arch).xpath("//a[@href='%s']" % SAMPLE_URL)
        self.assertEqual(len(links), 1, "le lien vers l'exemple est dans le formulaire")
        self.assertTrue(links[0].get("download"))

    def test_sample_imports_without_rejection(self):
        for code, name in (("SARD-10", "Sardine"), ("CREV-05", "Crevette")):
            self._make_pallet(
                self._make_product(name, code), 50, owner=self.alpha, name=code
            )
        request = self._make_request()
        with file_open(SAMPLE_URL.lstrip("/"), "rb") as sample:
            raw = base64.b64encode(sample.read())
        self._import(request, None, filename="exemple_demande_sortie.xlsx", raw=raw)
        self.assertEqual(request.accepted_count, 2)
        self.assertEqual(request.rejected_count, 0)

    def test_sample_button_next_to_import(self):
        arch = etree.fromstring(
            self.env["wms.outbound.request"].get_view(view_type="form")["arch"]
        )
        header = arch.xpath("//header")[0]
        names = [button.get("name") for button in header.xpath("button")]
        self.assertIn("action_download_import_sample", names)
        self.assertEqual(
            names.index("action_download_import_sample"),
            names.index("action_open_import_wizard") + 1,
            "à côté du bouton d'import",
        )
        action = self.env["wms.outbound.request"].action_download_import_sample()
        self.assertEqual(action["url"], SAMPLE_URL)

    def test_sample_button_through_the_web_client(self):
        """Le client web appelle un bouton avec les ids en premier argument
        (web/controllers/dataset.py call_button) : une méthode @api.model les
        recevait en argument positionnel et levait TypeError."""
        action = call_kw(
            self.env["wms.outbound.request"], "action_download_import_sample", [[]], {}
        )
        self.assertEqual(action["url"], SAMPLE_URL)
