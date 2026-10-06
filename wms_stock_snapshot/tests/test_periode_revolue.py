# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).

"""Le relevé mensuel date le mois révolu, jamais le mois en cours.

`action_run_monthly_snapshot` calculait le dernier jour du mois **courant** et
posait ce jour comme date du relevé, alors que son contenu s'arrête au jour de
l'exécution. Lancée le 9 octobre, elle produisait une ligne estampillée du
31 octobre portant le stock du 9 : une date dans l'avenir par rapport à son
propre contenu, et un contrôle de fin de mois qui échoue — donc un mois qui
passe sans facture.

Les lignes de contrat déclarent `recurring_invoicing_type = post-paid`, c'est
à dire la période qui vient de se clore. Le code contredisait la donnée qu'il
sert.

Ces tests gèlent l'horloge au 9 du mois et échouent sur le code d'avant.

Note : `freeze_time` gèle l'horloge Python, pas celle de PostgreSQL. Les
assertions portent donc sur des valeurs calculées par le code, jamais sur
`create_date`.
"""

from datetime import date

from freezegun import freeze_time

from odoo import fields
from odoo.tests.common import TransactionCase, tagged

from .test_wms_stock_snapshot import SnapshotFixtureMixin


# Pas de `post_install`, délibérément : tout ce fichier de tests tourne à
# l'installation du module, et la fixture `_make_done_picking` en dépend.
# En `post_install`, `wms_reception_control` est là et refuse de valider une
# réception sans fiche de contrôle — une garde que les classes voisines ne
# rencontrent jamais, et qui n'a rien à voir avec ce qu'on mesure ici.
# Odoo 20 place une classe sans étiquette en post_install, où les gardes des modules
# installés après celui-ci s'appliquent ; at_install garde la position de 19.0.
@tagged("at_install", "-post_install")
class TestPeriodeRevolue(SnapshotFixtureMixin, TransactionCase):
    """Écart 9 — le relevé de fin de mois porte le mois écoulé."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._wms_setup_fixture()
        cls.Snapshot = cls.env["wms.stock.snapshot"]

    def _stock_recu_en_septembre(self):
        """Faire entrer la marchandise AVANT la date que le relevé vise.

        Sans cela le relevé du 30 septembre serait vide et ne prouverait
        rien : c'est la date du mouvement, pas celle de l'exécution, qui
        décide de ce que le relevé contient.
        """
        with freeze_time("2026-09-25"):
            self._make_done_picking(10.0)

    def test_le_releve_mensuel_porte_le_mois_revolu(self):
        """Lancé le 9 octobre, il date du 30 septembre — pas du 31 octobre."""
        self._stock_recu_en_septembre()
        with freeze_time("2026-10-09"):
            self.Snapshot.action_run_monthly_snapshot()
        lignes = self.Snapshot.search([("snapshot_type", "=", "monthly")])
        self.assertTrue(lignes, "le relevé mensuel doit exister")
        self.assertEqual(
            set(lignes.mapped("date")),
            {date(2026, 9, 30)},
            "le relevé de fin de mois porte le dernier jour du mois écoulé",
        )

    def test_le_releve_ne_se_date_jamais_dans_l_avenir(self):
        """L'invariant qui vaut tous les autres.

        Écrit comme invariant et non comme égalité : il doit survivre à un
        changement du jour d'exécution du cron.
        """
        self._stock_recu_en_septembre()
        with freeze_time("2026-10-09"):
            self.Snapshot.action_run_monthly_snapshot()
            aujourdhui = fields.Date.today()
        for ligne in self.Snapshot.search([("snapshot_type", "=", "monthly")]):
            self.assertLess(
                ligne.date,
                aujourdhui,
                "une pièce de facturation ne peut pas être datée du futur",
            )

    def test_la_borne_de_calcul_est_la_date_posee(self):
        """Le contenu doit correspondre à la date, pas au jour d'exécution.

        C'est la borne qui décide du contenu (`_compute_qty_at_date`) : la
        faire coïncider avec la date posée suffit à rendre l'un cohérent
        avec l'autre.
        """
        bornes = []
        calcul_reel = type(self.Snapshot)._compute_qty_at_date

        def espion(soi, snapshot_date, owner_id=None):
            bornes.append(snapshot_date)
            return calcul_reel(soi, snapshot_date, owner_id=owner_id)

        self._stock_recu_en_septembre()
        self.patch(type(self.Snapshot), "_compute_qty_at_date", espion)
        with freeze_time("2026-10-09"):
            self.Snapshot.action_run_monthly_snapshot()
        self.assertTrue(bornes, "le calcul doit avoir été sollicité")
        self.assertEqual(
            set(bornes),
            {date(2026, 9, 30)},
            "la borne de calcul est la date du relevé, pas le jour d'exécution",
        )
