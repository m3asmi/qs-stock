# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Matrice des droits, vérifiée sur les groupes EFFECTIFS.

Depuis le 2026-10-03, la matrice suit la logique d'Odoo 19 : un privilège par
domaine (Exploitation, Facturation), des niveaux dont chacun implique le
précédent. Un `implied_ids` se lit mal : un niveau peut acquérir un droit par
un intermédiaire sans le déclarer. Les tests portent donc sur la clôture
transitive des groupes de l'utilisateur, jamais sur la déclaration.

Les niveaux posés par d'autres modules (palier N, écart de chargement,
Direction de la facturation) sont vérifiés dans ces modules.
"""

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase

from odoo.addons.wms_security.profile_migration import reassign_removed_profiles

# Niveaux du privilège Exploitation, du bas vers le haut.
EXPLOITATION = [
    "group_cariste",
    "group_chef_equipe",
    "group_coordinateur_logistique",
    "group_responsable_logistique",
]
# Niveaux du privilège Facturation définis ici (Direction : wms_3pl_billing).
FACTURATION = ["group_tariff_read", "group_commercial", "group_finance"]
PROFILES = EXPLOITATION + ["group_commercial", "group_finance", "group_client_portail"]
ACTS = (
    "group_derogation_request",
    "group_derogation_authorize",
    "group_tariff_read",
    "group_tariff_propose",
    "group_tariff_validate",
)


class TestRoleMatrix(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users = {}
        for profile in PROFILES:
            group = cls.env.ref(f"wms_security.{profile}")
            cls.users[profile] = cls.env["res.users"].create({
                "name": profile,
                "login": f"{profile}@wms.test",
                "group_ids": [(6, 0, [group.id])],
            })

    def _has(self, profile, xmlid):
        """Le niveau atteint-il ce groupe, transitivité comprise ?"""
        return self.users[profile].has_group(xmlid)

    def _group(self, xmlid):
        return self.env.ref(f"wms_security.{xmlid}")

    # ------------------------------------------------------------------
    # Forme Odoo : un privilège par domaine, des niveaux emboîtés
    # ------------------------------------------------------------------
    def test_each_domain_is_one_privilege(self):
        for levels, privilege in (
            (EXPLOITATION, "privilege_exploitation"),
            (FACTURATION, "privilege_facturation"),
        ):
            expected = self._group(privilege)
            for level in levels:
                self.assertEqual(
                    self._group(level).privilege_id, expected,
                    f"{level} doit être un niveau de {privilege}",
                )

    def test_each_level_implies_the_one_below(self):
        """La liste de niveaux d'Odoo 19 exige une chaîne totale.

        Odoo range les groupes d'un privilège selon le nombre de groupes du
        même privilège qu'ils impliquent : une chaîne donne 1, 2, 3, 4.
        """
        for levels in (EXPLOITATION, FACTURATION):
            for rank, level in enumerate(levels, start=1):
                group = self._group(level)
                in_privilege = group.all_implied_ids & group.privilege_id.group_ids
                self.assertEqual(len(in_privilege), rank, level)
                if rank > 1:
                    self.assertIn(self._group(levels[rank - 2]), group.all_implied_ids)

    def test_a_level_can_do_everything_its_subordinate_does(self):
        """Principe demandé par l'exploitant : le chef fait le travail du subordonné."""
        for levels in (EXPLOITATION, FACTURATION):
            for lower, upper in zip(levels, levels[1:]):
                missing = (
                    self._group(lower).all_implied_ids
                    - self._group(upper).all_implied_ids
                )
                self.assertFalse(missing, f"{upper} n'a pas {missing.mapped('name')}")

    def test_act_groups_have_no_privilege_of_their_own(self):
        for act in ACTS:
            if act == "group_tariff_read":
                continue  # premier niveau de Facturation
            self.assertFalse(self._group(act).privilege_id, act)

    def test_removed_profiles_are_gone(self):
        for xmlid in ("group_receptionniste", "group_direction_generale"):
            self.assertFalse(
                self.env.ref(f"wms_security.{xmlid}", raise_if_not_found=False)
            )

    # ------------------------------------------------------------------
    # Table de vérité des actes
    # ------------------------------------------------------------------
    def test_complete_level_act_truth_table(self):
        request, authorize = "group_derogation_request", "group_derogation_authorize"
        read, propose, validate = (
            "group_tariff_read", "group_tariff_propose", "group_tariff_validate"
        )
        expected = {
            "group_cariste": {request},
            "group_chef_equipe": {request},
            "group_coordinateur_logistique": {request, authorize},
            "group_responsable_logistique": {request, authorize, read},
            "group_commercial": {read, propose},
            "group_finance": {read, propose, validate},
            "group_client_portail": set(),
        }
        for profile in PROFILES:
            actual = {act for act in ACTS if self._has(profile, f"wms_security.{act}")}
            self.assertEqual(actual, expected[profile], profile)

    def test_operator_requests_but_does_not_authorize(self):
        """Décision du 2026-10-03 : l'autorisation commence au Coordinateur."""
        self.assertTrue(self._has("group_cariste", "wms_security.group_derogation_request"))
        self.assertFalse(
            self._has("group_cariste", "wms_security.group_derogation_authorize")
        )

    def test_the_two_derogation_acts_are_disjoint(self):
        request = self._group("group_derogation_request")
        authorize = self._group("group_derogation_authorize")
        self.assertNotIn(authorize, request.all_implied_ids)
        self.assertNotIn(request, authorize.all_implied_ids)

    # ------------------------------------------------------------------
    # Finance : facturation et lecture, jamais l'exécution en entrepôt
    # ------------------------------------------------------------------
    def test_finance_reaches_no_derogation_right(self):
        for act in ("group_derogation_request", "group_derogation_authorize"):
            self.assertFalse(self._has("group_finance", f"wms_security.{act}"))

    def test_finance_keeps_its_billing_rights(self):
        self.assertTrue(self._has("group_finance", "wms_security.group_tariff_validate"))
        self.assertTrue(self._has("group_finance", "account.group_account_invoice"))

    # ------------------------------------------------------------------
    # Colonne Stock
    # ------------------------------------------------------------------
    def test_stock_rights_follow_the_matrix(self):
        """Écarts 2 et 3 : Commercial et Finance sans groupe stock.

        Odoo n'a pas de groupe stock en lecture seule, et `group_stock_user`
        donnerait l'écriture. Finance lit le stock par des droits de
        lecture posés modèle par modèle.
        """
        for profile in PROFILES:
            self.assertEqual(
                self._has(profile, "stock.group_stock_user"),
                profile in EXPLOITATION,
                f"{profile} : colonne Stock",
            )

    def test_only_the_responsable_manages_stock(self):
        for profile in EXPLOITATION[:-1]:
            self.assertFalse(self._has(profile, "stock.group_stock_manager"), profile)
        self.assertTrue(
            self._has("group_responsable_logistique", "stock.group_stock_manager")
        )

    def test_the_documented_gaps_are_exactly_three(self):
        from pathlib import Path as _P
        doc = _P(__file__).resolve().parents[2] / "docs" / "matrice_droits_acces_MKZ.md"
        text = doc.read_text(encoding="utf-8").lower()
        for marker in ("écart n°1", "écart n°2", "écart n°3"):
            self.assertIn(marker, text, f"{marker} absent du document d'arbitrage")

    # ------------------------------------------------------------------
    # Portail et administration technique hors de l'échelle
    # ------------------------------------------------------------------
    def test_portal_reaches_no_internal_group(self):
        for internal in ("stock.group_stock_user", "base.group_user", *[
            f"wms_security.{act}" for act in ACTS
        ]):
            self.assertFalse(self._has("group_client_portail", internal), internal)

    def test_flow052_portal_location_read_is_rejected(self):
        portal = self.users["group_client_portail"]
        with self.assertRaises(AccessError):
            self.env(user=portal)["stock.location"].search([], limit=1).read(["name"])

    def test_no_level_reaches_technical_administration(self):
        for profile in PROFILES:
            self.assertFalse(self._has(profile, "base.group_system"), profile)

    # ------------------------------------------------------------------
    # Migration des profils retirés
    # ------------------------------------------------------------------
    def test_migration_moves_users_of_a_removed_profile(self):
        """Un utilisateur d'un profil retiré reçoit ses groupes de remplacement."""
        old = self.env["res.groups"].create({"name": "Profil retiré (test)"})
        self.env["ir.model.data"].create({
            "module": "wms_security", "name": "group_test_removed",
            "model": "res.groups", "res_id": old.id,
        })
        user = self.env["res.users"].create({
            "name": "Ancien profil", "login": "removed@wms.test",
            "group_ids": [(6, 0, [old.id, self.env.ref("base.group_user").id])],
        })
        assigned = reassign_removed_profiles(self.env, {
            "wms_security.group_test_removed": (
                "wms_security.group_responsable_logistique",
                "account.group_account_manager",
                "wms_absent.group_absent",
            ),
        })
        self.assertEqual(assigned, 1)
        self.assertTrue(user.has_group("wms_security.group_responsable_logistique"))
        self.assertTrue(user.has_group("account.group_account_manager"))

    def test_migration_also_moves_users_holding_the_profile_by_implication(self):
        old = self.env["res.groups"].create({"name": "Profil retiré impliqué (test)"})
        self.env["ir.model.data"].create({
            "module": "wms_security", "name": "group_test_removed_implied",
            "model": "res.groups", "res_id": old.id,
        })
        carrier = self.env["res.groups"].create({
            "name": "Groupe qui l'implique (test)",
            "implied_ids": [(4, old.id)],
        })
        user = self.env["res.users"].create({
            "name": "Profil hérité", "login": "removed_implied@wms.test",
            "group_ids": [(6, 0, [carrier.id, self.env.ref("base.group_user").id])],
        })
        reassign_removed_profiles(self.env, {
            "wms_security.group_test_removed_implied": ("wms_security.group_cariste",),
        })
        self.assertIn(self.env.ref("wms_security.group_cariste"), user.group_ids)

    def test_migration_maps_the_two_removed_profiles(self):
        from odoo.addons.wms_security.profile_migration import REMOVED_PROFILES
        self.assertEqual(
            REMOVED_PROFILES["wms_security.group_receptionniste"],
            ("wms_security.group_cariste",),
        )
        self.assertEqual(
            REMOVED_PROFILES["wms_security.group_direction_generale"],
            (
                "wms_security.group_responsable_logistique",
                ("wms_3pl_billing.group_dg", "wms_security.group_finance"),
                "account.group_account_manager",
            ),
        )

    def test_migration_falls_back_when_the_preferred_group_is_absent(self):
        """Sans wms_3pl_billing, la Direction générale garde la validation des
        tarifs par Finance."""
        old = self.env["res.groups"].create({"name": "Direction retirée (test)"})
        self.env["ir.model.data"].create({
            "module": "wms_security", "name": "group_test_removed_dg",
            "model": "res.groups", "res_id": old.id,
        })
        user = self.env["res.users"].create({
            "name": "Ancienne direction", "login": "removed_dg@wms.test",
            "group_ids": [(6, 0, [old.id, self.env.ref("base.group_user").id])],
        })
        reassign_removed_profiles(self.env, {
            "wms_security.group_test_removed_dg": (
                ("wms_absent.group_absent", "wms_security.group_finance"),
            ),
        })
        self.assertTrue(user.has_group("wms_security.group_tariff_validate"))

    def test_a_user_without_any_wms_profile_keeps_its_rights(self):
        plain = self.env["res.users"].create({
            "name": "Sans profil métier", "login": "plain@wms.test",
        })
        for profile in PROFILES:
            self.assertFalse(plain.has_group(f"wms_security.{profile}"))
        self.assertTrue(plain.has_group("base.group_user"))
