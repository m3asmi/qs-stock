# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Une prestation rendue garde la trace de qui l'a confirmée, et quand."""

from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged("post_install", "-at_install")
class TestServiceEventChatter(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        client = cls.env["res.partner"].create({"name": "Client prestations suivi"})
        cls.contract = cls.env["contract.contract"].create(
            {"name": "Contrat prestations suivi", "partner_id": client.id}
        )
        cls.catalog = cls.env["wms.service.catalog"].create(
            {"code": "CHATTER_FILM", "name": "Filmage (suivi)"}
        )
        cls.commercial = new_test_user(
            cls.env,
            login="service_chatter_commercial",
            groups="base.group_user,wms_security.group_commercial",
        )

    def test_confirming_a_proposed_service_is_recorded_in_its_chatter(self):
        arch = self.env["wms.service.event"].get_views([(False, "form")])
        self.assertIn("<chatter", arch["views"]["form"]["arch"])
        event = (
            self.env["wms.service.event"]
            .with_user(self.commercial)
            .create(
                {
                    "catalog_id": self.catalog.id,
                    "contract_id": self.contract.id,
                    "quantity": 2,
                    "state": "proposed",
                }
            )
        )
        # Le suivi d'Odoo s'écrit au précommit, et ne trace pas un
        # enregistrement créé dans la même transaction.
        self.env.flush_all()
        self.env.cr.flush()
        event.action_confirm()
        self.env.flush_all()
        self.env.cr.flush()
        label = dict(event._fields["state"]._description_selection(event.env))[
            "confirmed"
        ]
        tracked = event.message_ids.filtered(
            lambda message: message.author_id == self.commercial.partner_id
            and label in str(message.body)
        )
        self.assertEqual(len(tracked), 1)
