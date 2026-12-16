# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

"""La facturation de fin de mois couvre le mois révolu.

`action_wms_billing_month_end` bornait sur le mois **courant** : lancée le
9 octobre, elle facturait « 1 → 31 octobre » alors que vingt-deux jours
n'avaient pas eu lieu. Les six lignes de contrat déclarent pourtant
`recurring_invoicing_type = post-paid` — la période qui vient de se clore.

Le préjudice n'était pas qu'une assiette tronquée. Les prestations, la
manutention et l'assurance du reste du mois ne tombaient dans **aucune**
période — ni celle-ci, ni la suivante qui borne sur le mois d'après — et
étaient donc perdues définitivement.

Et pour un client au forfait, ce n'était pas une facture fausse : c'était
**pas de facture du tout**. La continuité de la série horaire parcourait les
heures jusqu'à la fin du mois courant, déclarait manquantes celles qui
n'étaient pas advenues, levait — et l'exception était avalée par le
`except Exception` de la boucle de facturation, qui se contentait
d'incrémenter un compteur d'erreurs.
"""

import datetime

from odoo.tests import tagged

from .common_overrun_billing import TestWmsOverrunBillingBase


@tagged("post_install", "-at_install")
class TestPeriodeFactureeRevolue(TestWmsOverrunBillingBase):
    """Écart 9 — la facturation de fin de mois porte le mois écoulé."""

    def test_la_periode_est_le_mois_revolu(self):
        """La borne de production, lue directement."""
        Contract = self.env["contract.contract"]
        debut, fin = Contract._wms_billing_period(datetime.date(2026, 10, 9))
        self.assertEqual(debut, datetime.date(2026, 9, 1))
        self.assertEqual(fin, datetime.date(2026, 9, 30))

    def test_la_periode_ne_couvre_jamais_un_jour_non_advenu(self):
        """L'invariant, écrit comme invariant et non comme égalité.

        Il doit survivre à un changement du jour d'exécution du cron : quelle
        que soit la date, la période facturée est close.
        """
        Contract = self.env["contract.contract"]
        for jour in (1, 9, 15, 28):
            reference = datetime.date(2026, 10, jour)
            _debut, fin = Contract._wms_billing_period(reference)
            self.assertLess(
                fin,
                reference,
                "facturer une période non close est impossible par construction",
            )

    def test_le_passage_de_decembre_a_janvier(self):
        """Le seul bord qui casse les formules naïves."""
        Contract = self.env["contract.contract"]
        debut, fin = Contract._wms_billing_period(datetime.date(2027, 1, 5))
        self.assertEqual(debut, datetime.date(2026, 12, 1))
        self.assertEqual(fin, datetime.date(2026, 12, 31))

    def test_un_client_au_forfait_est_facture_et_non_mis_en_echec(self):
        """Le mode de panne « un mois sans facture », prouvé fermé.

        La série horaire ne couvre que le mois révolu, et rien au-delà —
        c'est exactement ce que la tâche horaire de production peut avoir
        produit. Avant, la continuité réclamait les heures du mois courant
        qui n'étaient pas advenues, levait, et le client n'avait pas de
        facture.
        """
        self._tariff(forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0)
        self._forfait_line(date_start=datetime.date(2026, 1, 1))
        facture = self.env["contract.contract"]._wms_billing_period()[0]
        self._full_month_series(
            facture.year, facture.month, overrun_block=(24, [200] * 60)
        )
        resultat = self.env["contract.contract"].action_wms_billing_month_end()
        self.assertEqual(
            resultat.get("error_count", 0),
            0,
            "aucun contrat ne doit tomber en erreur : c'est ainsi qu'un mois "
            "passait sans facture",
        )
        self.assertTrue(
            self.env["account.move"].search(
                [
                    ("x_wms_contract_id", "=", self.contract.id),
                    ("x_wms_period_start", "=", facture),
                ],
                limit=1,
            ),
            "le client au forfait a bien sa facture du mois révolu",
        )
