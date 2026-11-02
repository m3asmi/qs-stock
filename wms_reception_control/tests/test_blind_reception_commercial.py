# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La case « Réception à l'aveugle » se règle sur la société, ses contacts la
suivent (relecture codex de r3-reception-aveugle, décision du pilote du
2 novembre 2026).

La fiche de contrôle lit la case de la société du propriétaire
(``commercial_partner_id``) : celle d'un contact, réglable à part, ne faisait
rien. Elle devient un champ commercial, comme les conditions de paiement :
recopiée de la société vers ses contacts, et en lecture seule sur un contact.
"""

from lxml import etree

from odoo.tests.common import TransactionCase


class TestBlindReceptionCommercial(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.partner"].create(
            {"name": "Client Aveugle", "is_company": True}
        )

    def test_a_contact_follows_its_company_box(self):
        self.company.wms_blind_reception = True
        contact = self.env["res.partner"].create(
            {"name": "Contact Aveugle", "parent_id": self.company.id}
        )
        self.assertTrue(contact.wms_blind_reception, "le contact suit sa société")
        self.company.wms_blind_reception = False
        self.assertFalse(contact.wms_blind_reception, "décochée, aussi")
        self.company.wms_blind_reception = True
        self.assertTrue(contact.wms_blind_reception, "recochée, aussi")

    def test_a_contact_moved_to_another_company_takes_its_box(self):
        # Odoo ne recopie que les champs commerciaux remplis : décochée sur la
        # nouvelle société, la case restait cochée sur le contact déplacé.
        self.company.wms_blind_reception = True
        contact = self.env["res.partner"].create(
            {"name": "Contact Déplacé", "parent_id": self.company.id}
        )
        other = self.env["res.partner"].create(
            {"name": "Client Voyant", "is_company": True}
        )
        contact.parent_id = other
        self.assertFalse(contact.wms_blind_reception, "il suit sa nouvelle société")

    def test_the_box_is_read_only_on_a_contact(self):
        arch = self.env["res.partner"].get_views([(False, "form")])["views"]["form"][
            "arch"
        ]
        field = etree.fromstring(arch).xpath("//field[@name='wms_blind_reception']")
        self.assertTrue(field, "la case est sur la fiche partenaire")
        self.assertEqual(field[0].get("readonly"), "parent_id")
