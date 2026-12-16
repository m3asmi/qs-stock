# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Une demande sans fichier source n'affiche pas « false » à sa place.

Une demande saisie à la main n'a ni fichier ni nom de fichier : le bloc
« Document d'origine » affichait alors « false » sous les deux libellés.
"""

from lxml import etree

from odoo.tests.common import TransactionCase


class TestSourceDocumentView(TransactionCase):
    def test_file_fields_hidden_without_file(self):
        arch = etree.fromstring(
            self.env["wms.outbound.request"].get_view(view_type="form")["arch"]
        )
        for name in ("filename", "raw_file"):
            fields = arch.xpath("//field[@name='%s']" % name)
            self.assertEqual(len(fields), 1, name)
            self.assertEqual(
                fields[0].get("invisible"),
                "not raw_file",
                "%s ne s'affiche que lorsqu'un fichier a été importé" % name,
            )
