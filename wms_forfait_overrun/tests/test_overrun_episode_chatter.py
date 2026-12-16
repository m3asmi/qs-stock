# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Un épisode de dépassement garde la trace de chaque changement de statut."""

from datetime import datetime

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.wms_forfait_overrun.models.wms_overrun_episode import (
    TOLERATED,
    WATCHED,
)


@tagged("post_install", "-at_install")
class TestOverrunEpisodeChatter(TransactionCase):
    def test_an_open_episode_moving_to_watched_is_recorded_in_its_chatter(self):
        arch = self.env["wms.overrun.episode"].get_views([(False, "form")])
        self.assertIn("<chatter", arch["views"]["form"]["arch"])
        owner = self.env["res.partner"].create({"name": "Client dépassement suivi"})
        contract = self.env["contract.contract"].create(
            {"name": "Contrat dépassement suivi", "partner_id": owner.id}
        )
        episode = self.env["wms.overrun.episode"].create(
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "start_datetime": datetime(2026, 5, 1, 0, 0, 0),
                "state": TOLERATED,
            }
        )
        # Le suivi d'Odoo s'écrit au précommit, et ne trace pas un
        # enregistrement créé dans la même transaction.
        self.env.flush_all()
        self.env.cr.flush()
        # Ce que fait le relevé horaire tant que l'épisode reste ouvert.
        episode.write({"state": WATCHED})
        self.env.flush_all()
        self.env.cr.flush()
        label = dict(episode._fields["state"]._description_selection(episode.env))[
            WATCHED
        ]
        tracked = episode.message_ids.filtered(
            lambda message: label in str(message.body)
        )
        self.assertEqual(len(tracked), 1)
