# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le mécanisme qui pose une politique N3 livrée.

``_wms_apply_n3_policy`` ne bascule que les sociétés restées au réglage
d'usine. Les valeurs livrées pour le client et le rejeu de son fichier de données sont
vérifiés par la recette du déploiement ; ici, le
mécanisme seul, avec des valeurs propres au test.
"""

from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestN3PolicyApply(TransactionCase):
    def _apply_policy(self):
        """Ce que font le fichier de données et la migration, avec d'autres valeurs."""
        self.env["res.company"]._wms_apply_n3_policy("conditionnel", 777000.0)

    def _company(self, name, **vals):
        return self.env["res.company"].create({"name": name, **vals})

    def test_a_decided_setting_is_never_overwritten(self):
        kept_strict = self._company(
            "Société toujours décidée", wms_seuil_n3=250000.0
        )
        own_threshold = self._company(
            "Société seuil propre",
            wms_n3_mode="conditionnel",
            wms_seuil_n3=400000.0,
        )
        self._apply_policy()
        self.assertEqual(kept_strict.wms_n3_mode, "toujours")
        self.assertEqual(kept_strict.wms_seuil_n3, 250000.0)
        self.assertEqual(own_threshold.wms_seuil_n3, 400000.0)

    def test_replaying_changes_nothing_once_applied(self):
        company = self._company("Société rejouée")
        self._apply_policy()
        # La société d'usine a bien basculé sur les valeurs appliquées.
        self.assertEqual(company.wms_n3_mode, "conditionnel")
        self.assertEqual(company.wms_seuil_n3, 777000.0)
        company.wms_seuil_n3 = 600000.0
        self._apply_policy()
        self.assertEqual(company.wms_seuil_n3, 600000.0)

    def test_companies_of_different_currencies_all_receive_the_policy(self):
        """One base, several companies in their own currency: the policy is
        posed on each, without "Got multiple currencies"."""
        companies = self._company(
            "Société en euros", currency_id=self.env.ref("base.EUR").id
        ) | self._company(
            "Société en dollars", currency_id=self.env.ref("base.USD").id
        )
        self.assertEqual(len(companies.currency_id), 2)
        self._apply_policy()
        for company in companies:
            self.assertEqual(company.wms_n3_mode, "conditionnel")
            self.assertEqual(company.wms_seuil_n3, 777000.0)
