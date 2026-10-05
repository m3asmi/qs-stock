# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Les paliers de validation découlent des niveaux d'Exploitation (2026-10-03).

N1 au Chef d'équipe, N2 au Coordinateur, N3 au Responsable logistique : un
responsable valide ce que valide son subordonné, sans case à cocher à part.
"""
from odoo.tests.common import TransactionCase, new_test_user

from . import test_n3_in_place

TIERS = (
    "wms_picking_workflow.group_n1_magasinier",
    "wms_picking_workflow.group_n2_chef_entrepot",
    "wms_picking_workflow.group_n3_resp_logistique",
)


class TestLevelsTiers(TransactionCase):
    def test_each_level_carries_its_tier_and_those_below(self):
        expected = {
            "wms_security.group_cariste": 0,
            "wms_security.group_chef_equipe": 1,
            "wms_security.group_coordinateur_logistique": 2,
            "wms_security.group_responsable_logistique": 3,
        }
        for level, reached in expected.items():
            user = new_test_user(
                self.env, login=f"tier_{level.split('.')[1]}", groups=level
            )
            for rank, tier in enumerate(TIERS, start=1):
                self.assertEqual(user.has_group(tier), rank <= reached, f"{level} {tier}")

    def test_tiers_have_no_privilege_of_their_own(self):
        for tier in TIERS:
            self.assertFalse(self.env.ref(tier).privilege_id, tier)


class TestLevelsApproveTheirTier(test_n3_in_place.TestN3InPlace):
    """Toute la suite « N3 à la place », rejouée avec des utilisateurs qui ne
    portent qu'un niveau d'Exploitation : le palier coché à la main n'existe
    plus, le niveau doit en faire un approbateur effectif (revue du
    2026-10-03 : base_tier_validation ne lit que les membres directs)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users = {
            tier: cls.env["res.users"].create(
                {
                    "name": "Niveau %s" % tier,
                    "login": "level_tier_%s" % tier,
                    "group_ids": [(6, 0, [cls.env.ref(level).id])],
                }
            )
            for tier, level in (
                ("n1", "wms_security.group_chef_equipe"),
                ("n2", "wms_security.group_coordinateur_logistique"),
                ("n3", "wms_security.group_responsable_logistique"),
            )
        }

    def test_each_level_is_a_reviewer_of_its_own_tier_only(self):
        picking = self._reception()
        by_tier = {
            tier: picking.review_ids.filtered(
                lambda review, t=tier: review.definition_id
                == self.env.ref("wms_picking_workflow.tier_def_incoming_%s" % t)
            )
            for tier in ("n1", "n2", "n3")
        }
        for tier, review in by_tier.items():
            for other, user in self.users.items():
                self.assertEqual(
                    user in review.reviewer_ids, other == tier, f"{other} sur {tier}"
                )
