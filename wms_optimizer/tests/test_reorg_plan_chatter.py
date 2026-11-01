# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un plan de réorganisation garde la trace de qui l'a fait avancer, et quand."""

from odoo.tests import TransactionCase, tagged


@tagged("-at_install", "post_install")
class TestReorgPlanChatter(TransactionCase):
    def _end_request(self):
        # Le suivi d'Odoo s'écrit au précommit, et ne trace pas un
        # enregistrement créé dans la même transaction.
        self.env.flush_all()
        self.env.cr.flush()

    def test_accepting_a_plan_is_recorded_in_its_chatter(self):
        arch = self.env["wms.reorg.plan"].get_views([(False, "form")])
        self.assertIn("<chatter", arch["views"]["form"]["arch"])
        plan = self.env["wms.reorg.plan"].create({"plan_type": "daily"})
        self._end_request()
        plan.action_accept()
        self._end_request()
        tracked = self.env["mail.message"].search(
            [
                ("model", "=", "wms.reorg.plan"),
                ("res_id", "=", plan.id),
                ("body", "ilike", "Accepté"),
            ]
        )
        self.assertEqual(len(tracked), 1)
