# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

"""Les portes des tâches planifiées, et l'ACL de l'assistant.

`action_run_monthly_snapshot` portait seule une garde ; les trois autres
points d'entrée étaient publics, donc appelables en RPC, sans aucun contrôle.
Deux d'entre eux écrivent à des tiers — l'alerte de péremption crée des
activités et envoie des courriels, l'alerte de seuil écrit à la direction et
au commercial.

Le message compte autant que le type : `AccessError` hérite de `UserError`,
et l'ACL du modèle lèverait le même type depuis `create()`. Sans vérifier le
message, un test serait satisfait par un refus d'ACL et ne prouverait pas que
c'est la garde de la porte qui a refusé.
"""

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestSnapshotGuards(TransactionCase):
    """Écart 14 — trois méthodes publiques restaient sans contrôle."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Snapshot = cls.env["wms.stock.snapshot"]
        cls.plain = cls.env["res.users"].create(
            {
                "name": "Magasinier",
                "login": "wms_guards_plain",
                "group_ids": [(4, cls.env.ref("stock.group_stock_user").id)],
            }
        )
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Gestionnaire de stock",
                "login": "wms_guards_manager",
                "group_ids": [(4, cls.env.ref("stock.group_stock_manager").id)],
            }
        )

    def _assert_closed(self, method, fragment):
        with self.assertRaises(AccessError) as refus:
            getattr(self.Snapshot.with_user(self.plain), method)()
        self.assertIn(
            fragment,
            str(refus.exception),
            "seul le message atteste que c'est la garde de la porte qui a refusé",
        )

    def test_the_daily_entry_point_is_closed_to_a_plain_user(self):
        self._assert_closed("action_run_daily_snapshot", "relevé quotidien")

    def test_the_dlc_alert_is_closed_to_a_plain_user(self):
        """Elle crée des activités et envoie des courriels."""
        self._assert_closed("action_run_dlc_alert", "alerte de péremption")

    def test_the_threshold_alert_is_closed_to_a_plain_user(self):
        """Elle écrit à la direction et au commercial."""
        self._assert_closed("action_run_threshold_alert", "alerte de seuil")

    def test_the_monthly_entry_point_keeps_its_own_wording(self):
        """Le mensuel passe désormais par le même contrôle, sans changer de message.

        Un test existant s'appuie sur ce libellé ; le factoriser ne doit pas
        le déplacer.
        """
        self._assert_closed(
            "action_run_monthly_snapshot", "déclencher le relevé mensuel"
        )

    def test_a_manager_passes_the_guard(self):
        """Le contrôle laisse passer un gestionnaire, sans exécuter la porte.

        On éprouve le contrôle lui-même : appeler les portes ferait
        réellement partir des courriels.
        """
        self.assertIsNone(
            self.Snapshot.with_user(self.manager)._wms_check_snapshot_manager(
                "ne devrait pas être levé"
            )
        )

    def test_the_server_passes_the_guard(self):
        """Les tâches planifiées tournent en ``env.su`` et doivent passer."""
        self.assertTrue(self.Snapshot.env.su, "le test tourne en superutilisateur")
        self.assertIsNone(
            self.Snapshot._wms_check_snapshot_manager("ne devrait pas être levé")
        )

    def test_the_wizard_grants_no_more_than_the_model(self):
        """Écart B2 — l'ACL de l'assistant contredisait celle du modèle.

        L'assistant donnait `1,1,1,1` au magasinier, à qui le modèle refuse
        `create` : il ouvrait l'écran et échouait sur le `create` interne,
        sans message utile. Le refus doit arriver à l'ouverture.
        """
        with self.assertRaises(AccessError):
            self.env["wms.snapshot.wizard"].with_user(self.plain).create({})

    def test_a_manager_may_still_open_the_wizard(self):
        """Réduire l'assistant ne doit pas le fermer à ceux qui en ont besoin."""
        wizard = self.env["wms.snapshot.wizard"].with_user(self.manager).create({})
        self.assertTrue(wizard, "le gestionnaire ouvre l'assistant")
