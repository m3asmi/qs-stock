# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""INV-112 : l'auteur d'une prestation accessoire est celui qui la déclare.

La sonde des droits (2026-10-21) créait une prestation au nom d'un autre
utilisateur, puis en réécrivait l'auteur : la seule trace qui rend l'oubli ou
l'abus imputable se falsifiait. Joué en utilisateurs réels, jamais en sudo.
"""
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestServiceEventAuthor(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        client = cls.env["res.partner"].create({"name": "Client prestations auteur"})
        cls.contract = cls.env["contract.contract"].create(
            {"name": "Contrat prestations auteur", "partner_id": client.id}
        )
        cls.catalog = cls.env["wms.service.catalog"].create(
            {"code": "AUTHOR_FILM", "name": "Filmage (auteur)"}
        )
        cls.commercial = new_test_user(
            cls.env,
            login="service_author_commercial",
            groups="base.group_user,wms_security.group_commercial",
        )
        cls.other_user = new_test_user(
            cls.env,
            login="service_author_other",
            groups="base.group_user,wms_security.group_cariste",
        )

    def _values(self, **extra):
        return {
            "catalog_id": self.catalog.id,
            "contract_id": self.contract.id,
            "quantity": 5,
            **extra,
        }

    def test_01_l_auteur_est_le_declarant(self):
        Event = self.env["wms.service.event"].with_user(self.commercial)
        event = Event.create(self._values())
        self.assertEqual(event.user_id, self.commercial)
        # Se nommer soi-même reste permis : c'est ce qu'envoie le formulaire.
        event_self = Event.create(self._values(user_id=self.commercial.id))
        self.assertEqual(event_self.user_id, self.commercial)

    def test_02_auteur_jamais_usurpe_a_la_creation(self):
        with self.assertRaises((AccessError, UserError, ValidationError)):
            self.env["wms.service.event"].with_user(self.commercial).create(
                self._values(user_id=self.other_user.id)
            )

    def test_03_auteur_jamais_reecrit(self):
        event = self.env["wms.service.event"].with_user(self.commercial).create(
            self._values()
        )
        with self.assertRaises((AccessError, UserError, ValidationError)):
            event.with_user(self.commercial).write({"user_id": self.other_user.id})
        event.invalidate_recordset()
        self.assertEqual(event.user_id, self.commercial)

    def test_04_le_serveur_garde_la_main(self):
        """Une reprise de données ou un traitement serveur (sudo) attribue la
        prestation à son vrai déclarant."""
        event = self.env["wms.service.event"].sudo().create(
            self._values(user_id=self.other_user.id)
        )
        self.assertEqual(event.user_id, self.other_user)
        event.sudo().write({"user_id": self.commercial.id})
        self.assertEqual(event.user_id, self.commercial)
