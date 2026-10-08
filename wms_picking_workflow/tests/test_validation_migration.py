# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La mise à jour vers les groupes de validation garde à chacun ses droits.

Avant le 2026-10-08, un niveau d'Exploitation conférait son palier — le Chef
d'équipe le N1, le Coordinateur le N2, le Responsable logistique le N3 —,
chaque palier impliquait le précédent, un porteur du N2 approuvait à la place
des paliers N1 et N2, et les expéditions passaient par les groupes N1 et N2 des
réceptions. La base de test est installée dans l'état d'arrivée : chaque test
part de l'état d'avant, rétabli ici, joue la migration et lit ce que chacun a
reçu et ce qu'il peut approuver.
"""
from odoo.fields import Command

from odoo.addons.wms_picking_workflow.validation_migration import (
    migrate_validation_groups,
)

from .test_levels_tiers import RECEPTION, SHIPPING, _user
from .test_n3_in_place import PickingCase


class TestValidationMigration(PickingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.first, cls.second, cls.final = (ref(xmlid) for xmlid in RECEPTION)
        cls.out_first, cls.out_second = (ref(xmlid) for xmlid in SHIPPING)
        cls.validation = (
            cls.first | cls.second | cls.final | cls.out_first | cls.out_second
        )
        cls.names = {
            cls.first: "first",
            cls.second: "second",
            cls.final: "final",
            cls.out_first: "out_first",
            cls.out_second: "out_second",
        }
        cls.levels = {
            name: ref("wms_security.group_%s" % name)
            for name in (
                "cariste",
                "chef_equipe",
                "coordinateur_logistique",
                "responsable_logistique",
            )
        }
        # L'état d'avant : chaque niveau confère son palier, chaque palier
        # implique le précédent, les expéditions passent par les paliers N1/N2.
        cls.second.implied_ids = [Command.link(cls.first.id)]
        cls.final.implied_ids = [Command.link(cls.second.id)]
        for level, step in (
            ("chef_equipe", cls.first),
            ("coordinateur_logistique", cls.second),
            ("responsable_logistique", cls.final),
        ):
            cls.levels[level].implied_ids = [Command.link(step.id)]
        cls.out_n1 = ref("wms_picking_workflow.tier_def_outgoing_n1")
        cls.out_n2 = ref("wms_picking_workflow.tier_def_outgoing_n2")
        cls.out_n1.reviewer_group_id = cls.first
        cls.out_n2.reviewer_group_id = cls.second

        cls.users = {
            name: _user(cls.env, "migration_%s" % name, *xmlids)
            for name, xmlids in (
                ("operator", ("wms_security.group_cariste",)),
                ("chef", ("wms_security.group_chef_equipe",)),
                ("coordinator", ("wms_security.group_coordinateur_logistique",)),
                ("manager", ("wms_security.group_responsable_logistique",)),
                ("finance", ("wms_security.group_finance",)),
                ("commercial", ("wms_security.group_commercial",)),
                # Paliers cochés à la main, avant la décision du 2026-10-03.
                ("first_box", ("stock.group_stock_user", RECEPTION[0])),
                ("second_box", ("stock.group_stock_user", RECEPTION[1])),
                ("final_box", ("stock.group_stock_user", RECEPTION[2])),
            )
        }
        # Chef d'équipe par un groupe qui n'est pas un niveau : le palier N1 lui
        # venait par implication, mais l'ancien moteur n'en faisait pas un
        # approbateur — il ne doit rien gagner.
        carrier = cls.env["res.groups"].create(
            {
                "name": "Porte le niveau Chef d'équipe (test)",
                "implied_ids": [Command.link(cls.levels["chef_equipe"].id)],
            }
        )
        cls.users["carried"] = cls.env["res.users"].create(
            {
                "name": "carried",
                "login": "migration_carried@validation.test",
                "group_ids": [Command.set([carrier.id])],
            }
        )

    def _held(self, name):
        return {
            self.names[group]
            for group in self.users[name].all_group_ids & self.validation
        }

    def _can(self, picking, name):
        picking.invalidate_recordset(["can_review"])
        return picking.with_user(self.users[name]).can_review

    def _validated(self, picking):
        picking.invalidate_recordset(["validation_status"])
        return picking.validation_status == "validated"

    def test_each_user_receives_the_groups_of_what_they_approved(self):
        migrate_validation_groups(self.env)
        expected = {
            "operator": set(),
            "finance": set(),
            "commercial": set(),
            "carried": set(),
            "chef": {"first", "out_first"},
            "first_box": {"first", "out_first"},
            "coordinator": {"second", "out_second"},
            "second_box": {"second", "out_second"},
            # La validation finale approuve déjà à la place du deuxième
            # contrôle de réception ; en sortie, rien ne la remplace.
            "manager": {"final", "out_second"},
            "final_box": {"final", "out_second"},
        }
        for name, groups in expected.items():
            self.assertEqual(self._held(name), groups, name)
            user = self.users[name]
            self.assertEqual(
                user.group_ids & self.validation,
                user.all_group_ids & self.validation,
                "%s : posés en direct, rien par implication" % name,
            )

    def test_the_level_design_links_are_removed(self):
        migrate_validation_groups(self.env)
        for level in self.levels.values():
            self.assertFalse(level.all_implied_ids & self.validation, level.name)
        for group in self.validation:
            self.assertEqual(group.all_implied_ids & self.validation, group, group.name)

    def test_nobody_gains_or_loses_a_step(self):
        """Ce que chacun approuvait par son niveau, il l'approuve encore, pas plus."""
        migrate_validation_groups(self.env)
        # Le responsable valide seul réception et expédition, comme avant.
        for picking in (self._reception(), self._expedition()):
            picking.with_user(self.users["manager"]).validate_tier()
            self.assertTrue(self._validated(picking), picking.picking_type_code)
        # Le coordinateur fait les deux contrôles, jamais la validation finale.
        reception = self._reception()
        reception.with_user(self.users["coordinator"]).validate_tier()
        self.assertEqual(
            self._review(reception, "tier_def_incoming_n2").done_by,
            self.users["coordinator"],
        )
        self.assertNotEqual(
            self._review(reception, "tier_def_incoming_n3").status, "approved"
        )
        self.assertFalse(self._can(reception, "coordinator"))
        expedition = self._expedition()
        expedition.with_user(self.users["coordinator"]).validate_tier()
        self.assertTrue(self._validated(expedition))
        # Le chef d'équipe fait le premier contrôle et s'arrête là.
        for picking, second in (
            (self._reception(), "tier_def_incoming_n2"),
            (self._expedition(), "tier_def_outgoing_n2"),
        ):
            picking.with_user(self.users["chef"]).validate_tier()
            self.assertFalse(self._can(picking, "chef"), picking.picking_type_code)
            self.assertNotEqual(self._review(picking, second).status, "approved")
        # L'opérateur et le chef d'équipe d'emprunt n'approuvaient rien.
        for name in ("operator", "carried"):
            for picking in (self._reception(), self._expedition()):
                self.assertFalse(self._can(picking, name), name)

    def test_shipping_definitions_move_to_the_shipping_groups(self):
        """Une expédition engagée avant la mise à jour suit ses nouveaux valideurs."""
        expedition = self._expedition()
        self.assertEqual(
            expedition.review_ids.definition_id.reviewer_group_id,
            self.first | self.second,
        )
        migrate_validation_groups(self.env)
        self.assertEqual(self.out_n1.reviewer_group_id, self.out_first)
        self.assertEqual(self.out_n2.reviewer_group_id, self.out_second)
        self.assertEqual(
            self._review(expedition, "tier_def_outgoing_n1").reviewer_ids,
            self.out_first.user_ids,
        )
        self.assertEqual(
            self._review(expedition, "tier_def_outgoing_n2").reviewer_ids,
            self.out_second.user_ids,
        )

    def test_an_administrator_choice_of_group_is_kept(self):
        manager_group = self.env.ref("stock.group_stock_manager")
        self.out_n2.reviewer_group_id = manager_group
        migrate_validation_groups(self.env)
        self.assertEqual(self.out_n2.reviewer_group_id, manager_group)
        self.assertEqual(self.out_n1.reviewer_group_id, self.out_first)

    def test_running_it_again_changes_nothing(self):
        migrate_validation_groups(self.env)
        before = {name: user.group_ids for name, user in self.users.items()}
        # Après la mise à jour, l'administrateur donne un contrôle à l'opérateur :
        # le rejouer ne doit pas l'étendre à la sortie.
        self.users["operator"].group_ids = [Command.link(self.second.id)]
        migrate_validation_groups(self.env)
        self.assertEqual(self._held("operator"), {"second"})
        for name, groups in before.items():
            if name != "operator":
                self.assertEqual(self.users[name].group_ids, groups, name)
        self.assertEqual(self.out_n1.reviewer_group_id, self.out_first)
        self.assertEqual(self.out_n2.reviewer_group_id, self.out_second)
