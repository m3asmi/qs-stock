# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La mise à jour vers le groupe de saisie garde à chacun son droit (2026-10-08).

Avant, l'assistant « Add a Line » s'ouvrait par deux droits du module, l'un au
niveau Coordinateur logistique, l'autre à l'administrateur de l'inventaire, et
son bouton suivait les mêmes groupes. La base de test est installée dans l'état
d'arrivée : chaque test rétablit ces deux droits sous leurs identifiants, joue
la migration et lit qui a reçu le groupe.
"""
from odoo.fields import Command
from odoo.tests.common import TransactionCase

from odoo.addons.wms_outbound_request.line_entry_migration import (
    migrate_line_entry_group,
)

LINE_ENTRY = "wms_outbound_request.group_outbound_line_entry"
# Les droits de l'assistant livrés avant le 2026-10-08, et leur groupe.
FORMER_ACCESS = {
    "wms_outbound_request.access_wms_outbound_line_add_coordinator": (
        "wms_security.group_coordinateur_logistique"
    ),
    "wms_outbound_request.access_wms_outbound_line_add_manager": (
        "stock.group_stock_manager"
    ),
}
# Ceux qui pouvaient ajouter une ligne, et eux seuls, reçoivent le groupe.
RECEIVE = {"coordinator", "manager", "stock_admin", "carried", "archived"}


class TestLineEntryMigration(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.group = ref(LINE_ENTRY)
        cls.former_groups = cls.env["res.groups"].union(
            ref(xmlid) for xmlid in FORMER_ACCESS.values()
        )
        # L'état d'avant : les deux droits, sous leurs identifiants.
        model_id = cls.env["ir.model"]._get_id("wms.outbound.line.add")
        for xmlid, group in FORMER_ACCESS.items():
            module, name = xmlid.split(".")
            access = cls.env["ir.access"].create(
                {
                    "name": name,
                    "model_id": model_id,
                    "group_id": ref(group).id,
                    "operation": "cru",
                }
            )
            cls.env["ir.model.data"].create(
                {
                    "module": module,
                    "name": name,
                    "model": "ir.access",
                    "res_id": access.id,
                }
            )

        def user(login, *xmlids, active=True):
            return cls.env["res.users"].create(
                {
                    "name": login,
                    "login": "%s@line-entry-migration.test" % login,
                    "group_ids": [Command.set([ref(xmlid).id for xmlid in xmlids])],
                    "active": active,
                }
            )

        cls.users = {
            "operator": user("operator", "wms_security.group_cariste"),
            "chef": user("chef", "wms_security.group_chef_equipe"),
            "coordinator": user(
                "coordinator", "wms_security.group_coordinateur_logistique"
            ),
            # Responsable logistique : Coordinateur et administrateur de
            # l'inventaire par implication.
            "manager": user("manager", "wms_security.group_responsable_logistique"),
            "stock_admin": user("stock_admin", "stock.group_stock_manager"),
            "storekeeper": user("storekeeper", "stock.group_stock_user"),
            "finance": user("finance", "wms_security.group_finance"),
            "commercial": user("commercial", "wms_security.group_commercial"),
            # Réactivé, il retrouve son droit.
            "archived": user(
                "archived", "wms_security.group_coordinateur_logistique", active=False
            ),
        }
        # Coordinateur par un groupe qui n'est pas un niveau : le droit lui
        # venait par implication, il le garde.
        coordinator_level = ref("wms_security.group_coordinateur_logistique")
        carrier = cls.env["res.groups"].create(
            {
                "name": "Porte le niveau Coordinateur (test)",
                "implied_ids": [Command.link(coordinator_level.id)],
            }
        )
        cls.users["carried"] = cls.env["res.users"].create(
            {
                "name": "carried",
                "login": "carried@line-entry-migration.test",
                "group_ids": [Command.set([carrier.id])],
            }
        )

    def _members(self):
        return (
            self.env["res.users"]
            .with_context(active_test=False)
            .search([("group_ids", "in", self.group.ids)])
        )

    def test_each_user_keeps_exactly_their_right(self):
        migrate_line_entry_group(self.env)
        for name, user in self.users.items():
            self.assertEqual(self.group in user.group_ids, name in RECEIVE, name)

    def test_nobody_else_receives_it(self):
        """Tous les porteurs d'avant, implications comprises — l'administrateur
        de la base aussi —, et personne d'autre."""
        could = (
            self.env["res.users"]
            .with_context(active_test=False)
            .search([])
            .filtered(lambda user: user.all_group_ids & self.former_groups)
        )
        migrate_line_entry_group(self.env)
        self.assertEqual(self._members(), could)

    def test_the_right_follows_the_group_after_update(self):
        migrate_line_entry_group(self.env)
        for xmlid in FORMER_ACCESS:
            self.assertFalse(self.env.ref(xmlid, raise_if_not_found=False), xmlid)
        wizard = self.env["wms.outbound.line.add"]
        for name in ("coordinator", "manager", "stock_admin", "carried"):
            self.assertTrue(
                wizard.with_user(self.users[name]).has_access("create"), name
            )
        for name in ("operator", "chef", "storekeeper"):
            self.assertFalse(
                wizard.with_user(self.users[name]).has_access("create"), name
            )

    def test_running_it_again_changes_nothing(self):
        migrate_line_entry_group(self.env)
        # Après la mise à jour, l'administrateur retire le groupe à l'un et le
        # donne à un autre : le rejeu ne défait ni n'étend ses choix.
        self.users["stock_admin"].group_ids = [Command.unlink(self.group.id)]
        self.users["operator"].group_ids = [Command.link(self.group.id)]
        before = {name: user.group_ids for name, user in self.users.items()}
        members = self._members()
        migrate_line_entry_group(self.env)
        for name, groups in before.items():
            self.assertEqual(self.users[name].group_ids, groups, name)
        self.assertEqual(self._members(), members)

    def test_a_database_without_the_former_rights_is_left_alone(self):
        for xmlid in FORMER_ACCESS:
            self.env.ref(xmlid).unlink()
        migrate_line_entry_group(self.env)
        self.assertFalse(self._members())
