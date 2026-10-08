# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Qui valide se règle par des groupes de validation (décision du 2026-10-08).

Trois groupes pour les réceptions — premier contrôle, deuxième contrôle,
validation finale —, deux pour les expéditions — premier et deuxième contrôle.
Chacun se voit sur la fiche utilisateur et s'y attribue seul, indépendamment du
niveau d'Exploitation : aucun niveau ne l'implique. Remplace la décision du
2026-10-03, où chaque niveau conférait son palier.
"""
from odoo.fields import Command
from odoo.tests.common import TransactionCase

from .test_n3_in_place import ValidationCase

RECEPTION = (
    "wms_picking_workflow.group_n1_magasinier",
    "wms_picking_workflow.group_n2_chef_entrepot",
    "wms_picking_workflow.group_n3_resp_logistique",
)
SHIPPING = (
    "wms_picking_workflow.group_shipping_first_check",
    "wms_picking_workflow.group_shipping_second_check",
)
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
        """Premier contrôle et validation finale, sans le deuxième contrôle."""
        user = _user(
            self.env,
            "first_and_final",
            "stock.group_stock_user",
            RECEPTION[0],
            RECEPTION[2],
        )
        self.assertEqual(
            user.all_group_ids & self.validation,
            self.env.ref(RECEPTION[0]) | self.env.ref(RECEPTION[2]),
        )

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

    def test_an_operator_given_the_first_check_approves_the_first_step(self):
        operator = _user(
            self.env, "operator_first", "wms_security.group_cariste", RECEPTION[0]
        )
        picking = self._reception()
        picking.invalidate_recordset(["can_review"])
        self.assertTrue(picking.with_user(operator).can_review)
        picking.with_user(operator).validate_tier()
        first = self._review(picking, "tier_def_incoming_n1")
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
