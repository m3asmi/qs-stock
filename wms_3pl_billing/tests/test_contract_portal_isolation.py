# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Un client du portail ne lit que les lignes de ses propres contrats.

OCA contract donnait au portail la lecture de toutes les lignes et de toutes
les modifications de contrat : un client lisait les prix d'un autre (sonde des
droits du 2026-10-21). Joué en utilisateurs réels, jamais en sudo.
"""
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestContractPortalIsolation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env["product.product"].create(
            {"name": "Entreposage (isolation portail)", "type": "service"}
        )
        own = cls.env["res.partner"].create({"name": "Client portail propre"})
        other = cls.env["res.partner"].create({"name": "Client portail autre"})
        cls.portal = new_test_user(
            cls.env,
            login="contract_isolation_portal",
            groups="wms_security.group_client_portail",
        )
        cls.portal.partner_id.parent_id = own
        cls.own_contract, cls.own_line, cls.own_modification = cls._contract(own, 50.0)
        cls.other_contract, cls.other_line, cls.other_modification = cls._contract(
            other, 123.45
        )
        # Comme le fait OCA quand il ouvre le contrat au client : abonné.
        cls.own_contract.message_subscribe(partner_ids=cls.portal.partner_id.ids)
        cls.invoicing_user = new_test_user(
            cls.env,
            login="contract_isolation_invoicing",
            groups="base.group_user,account.group_account_invoice",
        )

    @classmethod
    def _contract(cls, partner, price):
        contract = cls.env["contract.contract"].create(
            {"name": f"Contrat {partner.name}", "partner_id": partner.id}
        )
        line = cls.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": cls.product.id,
                "name": "Entreposage",
                "quantity": 1,
                "price_unit": price,
                "recurring_next_date": "2026-11-01",
                "date_start": "2026-10-01",
            }
        )
        modification = cls.env["contract.modification"].create(
            {
                "contract_id": contract.id,
                "date": "2026-10-01",
                "description": f"Tarif {partner.name}",
            }
        )
        return contract, line, modification

    def test_01_le_portail_ne_trouve_pas_les_lignes_d_un_autre_client(self):
        Line = self.env["contract.line"].with_user(self.portal)
        self.assertFalse(Line.search([("id", "=", self.other_line.id)]))
        self.assertEqual(
            Line.search([("id", "in", (self.own_line | self.other_line).ids)]),
            self.own_line,
        )
        Modification = self.env["contract.modification"].with_user(self.portal)
        self.assertEqual(
            Modification.search(
                [("id", "in", (self.own_modification | self.other_modification).ids)]
            ),
            self.own_modification,
        )

    def test_02_le_portail_ne_lit_pas_par_identifiant(self):
        with self.assertRaises(AccessError):
            self.other_line.with_user(self.portal).read(["price_unit", "partner_id"])
        with self.assertRaises(AccessError):
            self.other_modification.with_user(self.portal).read(["description"])

    def test_03_le_portail_lit_ses_propres_lignes(self):
        line = self.own_line.with_user(self.portal)
        self.assertEqual(line.read(["price_unit"])[0]["price_unit"], 50.0)
        self.assertEqual(
            self.own_contract.with_user(self.portal).contract_line_ids, line
        )
        self.assertEqual(
            self.own_modification.with_user(self.portal).description,
            "Tarif Client portail propre",
        )

    def test_04_un_utilisateur_interne_garde_toutes_les_lignes(self):
        lines = self.own_line | self.other_line
        Line = self.env["contract.line"].with_user(self.invoicing_user)
        self.assertEqual(Line.search([("id", "in", lines.ids)]), lines)
        modifications = self.own_modification | self.other_modification
        self.assertEqual(
            self.env["contract.modification"]
            .with_user(self.invoicing_user)
            .search([("id", "in", modifications.ids)]),
            modifications,
        )
