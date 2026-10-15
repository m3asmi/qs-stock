# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Qui valide se règle par des groupes de validation (décisions du 2026-10-08
et du 2026-10-15).

Une approbation par flux : la validation de la réception, suivie de la
validation finale au-delà du seuil ou de l'écart, et la validation de
l'expédition. Chaque groupe se voit sur la fiche utilisateur et s'y attribue
seul, indépendamment du niveau d'Exploitation : aucun niveau ne l'implique.
Les premiers contrôles de réception et d'expédition ont disparu le 2026-10-15,
avec leurs paliers : le magasinier saisit et scanne, il n'approuve pas.
"""
import re

from odoo.fields import Command
from odoo.tests.common import TransactionCase

from .test_n3_in_place import ValidationCase

RECEPTION = (
    "wms_picking_workflow.group_n2_chef_entrepot",
    "wms_picking_workflow.group_n3_resp_logistique",
)
SHIPPING = ("wms_picking_workflow.group_shipping_second_check",)
REMOVED = (
    "wms_picking_workflow.group_n1_magasinier",
    "wms_picking_workflow.privilege_reception_first_check",
    "wms_picking_workflow.tier_def_incoming_n1",
    "wms_picking_workflow.group_shipping_first_check",
    "wms_picking_workflow.privilege_shipping_first_check",
    "wms_picking_workflow.tier_def_outgoing_n1",
)
# Le libellé de chaque groupe, de son privilège et de son palier : le métier.
LABELS = {
    "wms_picking_workflow.group_n2_chef_entrepot": "Reception validation",
    "wms_picking_workflow.privilege_reception_second_check": "Reception validation",
    "wms_picking_workflow.tier_def_incoming_n2": "Reception validation",
    "wms_picking_workflow.group_n3_resp_logistique": "Reception final validation",
    "wms_picking_workflow.privilege_reception_final_validation": (
        "Reception final validation"
    ),
    "wms_picking_workflow.tier_def_incoming_n3": "Reception final validation",
    "wms_picking_workflow.group_shipping_second_check": "Shipment validation",
    "wms_picking_workflow.privilege_shipping_second_check": "Shipment validation",
    "wms_picking_workflow.tier_def_outgoing_n2": "Shipment validation",
}
LEVEL_WORDS = re.compile(r"\bN[123]\b|magasinier|storekeeper", re.IGNORECASE)
EXPLOITATION = (
    "wms_security.group_cariste",
    "wms_security.group_chef_equipe",
    "wms_security.group_coordinateur_logistique",
    "wms_security.group_responsable_logistique",
)


def _user(env, login, *xmlids):
    return env["res.users"].create(
        {
            "name": login,
            "login": "%s@validation.test" % login,
            "group_ids": [Command.set([env.ref(xmlid).id for xmlid in xmlids])],
        }
    )


class TestValidationGroups(TransactionCase):
    """Les groupes eux-mêmes, sur la base telle que l'installation la livre."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.validation = cls.env["res.groups"].union(
            cls.env.ref(xmlid) for xmlid in RECEPTION + SHIPPING
        )

    def test_each_group_has_its_own_line_on_the_user_form(self):
        """Odoo 20 montre un privilège comme un choix entre ses groupes, et un
        groupe sans privilège seulement en mode développeur. Un privilège qui ne
        porte que ce groupe donne donc une ligne de la fiche, attribuable quoi
        qu'on choisisse sur les autres."""
        hierarchy = self.env["res.groups"]._get_view_group_hierarchy()
        shown = {
            privilege_id
            for category in hierarchy["categories"]
            for privilege_id in category["privilege_ids"]
        }
        for group in self.validation:
            privilege = group.privilege_id
            self.assertTrue(privilege, group.name)
            self.assertIn(privilege.id, shown, group.name)
            self.assertEqual(
                hierarchy["privileges"][privilege.id]["group_ids"],
                [group.id],
                group.name,
            )

    def test_groups_combine_freely(self):
        """Validation finale et validation de l'expédition, sans la validation
        de la réception."""
        user = _user(
            self.env,
            "final_and_shipment",
            "stock.group_stock_user",
            RECEPTION[1],
            SHIPPING[0],
        )
        self.assertEqual(
            user.all_group_ids & self.validation,
            self.env.ref(RECEPTION[1]) | self.env.ref(SHIPPING[0]),
        )

    def test_the_first_checks_are_gone(self):
        """Les premiers contrôles de réception et d'expédition, leurs privilèges
        et leurs paliers n'existent plus (2026-10-15)."""
        for xmlid in REMOVED:
            self.assertFalse(self.env.ref(xmlid, raise_if_not_found=False), xmlid)

    def test_labels_name_the_job(self):
        """Groupe, privilège et palier portent le nom du métier, jamais un
        numéro de niveau ni le magasinier."""
        for xmlid, label in LABELS.items():
            name = self.env.ref(xmlid).with_context(lang="en_US").name
            self.assertEqual(name, label, xmlid)
            self.assertFalse(LEVEL_WORDS.search(name), xmlid)

    def test_no_level_implies_a_validation_group(self):
        for level in EXPLOITATION:
            implied = self.env.ref(level).all_implied_ids
            self.assertFalse(implied & self.validation, level)

    def test_segregation_is_unchanged(self):
        """Finance, Commercial et portail n'ont aucun groupe de validation, et
        aucun groupe de validation ne mène à l'administration technique."""
        for profile in (
            "wms_security.group_commercial",
            "wms_security.group_finance",
            "wms_security.group_client_portail",
        ):
            implied = self.env.ref(profile).all_implied_ids
            self.assertFalse(implied & self.validation, profile)
        system = self.env.ref("base.group_system")
        for group in self.validation:
            self.assertNotIn(system, group.all_implied_ids, group.name)

    def test_a_new_installation_gives_them_to_nobody(self):
        """L'administrateur les attribue ; l'installation n'en donne aucun."""
        for group in self.validation.with_context(active_test=False):
            self.assertFalse(group.all_user_ids, group.name)


class TestValidationGroupsApprove(ValidationCase):
    """Ce qu'un groupe permet, indépendamment du niveau."""

    def _approved(self, picking):
        return picking.review_ids.filtered(lambda review: review.status == "approved")

    def test_an_operator_given_the_reception_validation_approves_it(self):
        operator = _user(
            self.env, "operator_reception", "wms_security.group_cariste", RECEPTION[0]
        )
        picking = self._reception()
        picking.invalidate_recordset(["can_review"])
        self.assertTrue(picking.with_user(operator).can_review)
        picking.with_user(operator).validate_tier()
        first = self._review(picking, "tier_def_incoming_n2")
        self.assertEqual(first.status, "approved")
        self.assertEqual(first.done_by, operator)
        self.assertFalse(first.comment, "il approuve en son nom")
        self.assertEqual(self._approved(picking), first)

    def test_a_level_without_validation_group_approves_nothing(self):
        for level in EXPLOITATION:
            user = _user(self.env, "level_%s" % level.split(".")[1], level)
            for picking in (self._reception(), self._expedition()):
                picking.invalidate_recordset(["can_review"])
                self.assertFalse(picking.with_user(user).can_review, level)
                picking.with_user(user).validate_tier()
                self.assertFalse(self._approved(picking), level)

    def test_reception_groups_never_act_on_a_shipping_step(self):
        user = _user(self.env, "all_reception", "stock.group_stock_user", *RECEPTION)
        picking = self._expedition()
        picking.invalidate_recordset(["can_review"])
        self.assertFalse(picking.with_user(user).can_review)
        picking.with_user(user).validate_tier()
        self.assertFalse(self._approved(picking))

    def test_shipping_groups_never_act_on_a_reception_step(self):
        user = _user(self.env, "all_shipping", "stock.group_stock_user", *SHIPPING)
        picking = self._reception()
        picking.invalidate_recordset(["can_review"])
        self.assertFalse(picking.with_user(user).can_review)
        picking.with_user(user).validate_tier()
        self.assertFalse(self._approved(picking))
