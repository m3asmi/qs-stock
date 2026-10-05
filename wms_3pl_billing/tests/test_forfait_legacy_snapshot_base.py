# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Assiette du repli forfaitaire historique (``_wms_legacy_overrun_volume``).

Ce chemin est vivant dès que ``wms_forfait_overrun`` n'est pas installé :
``wms_3pl_billing`` ne l'a ni en dépendance ni en ``auto_install``, et
``_wms_forfait_overflow`` s'y replie explicitement.

Il facturait la SOMME de toutes les lignes de relevé de la période — soit
~30 lignes quotidiennes pour un mois — comparée à un seuil exprimé en
palettes : des palettes-jours face à des palettes, grandeur incohérente.
Sa propre docstring annonçait pourtant « le pic instantané du dernier
instantané de stock ». Ces tests figent l'assiette voulue : le relevé
**mensuel** le plus récent de la période, et lui seul.

Note sur les fixtures : la clé d'unicité de ``wms.stock.snapshot``
porte ``snapshot_type`` depuis TASK-100 (commit ``3ac4254``, ancêtre de
la base de cette branche). Deux lignes de types différents peuvent donc
partager la même date **et** le même emplacement — c'est exactement la
configuration de production que TASK-100 a rendue possible, et c'est
elle qui fait compter deux fois le dernier jour du mois.
``test_daily_and_monthly_on_the_same_key_count_once`` la reproduit à
l'identique. Les autres tests posent les deux types sur deux
emplacements distincts, par lisibilité des scénarios : le domaine fautif
ne filtrait pas non plus sur l'emplacement, la mesure est la même.
"""

import datetime
import logging
from unittest.mock import patch

from odoo.tests import common, tagged

from odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot import (
    with_snapshot_creation_capability,
)

from .test_wms_3pl_billing import _wms_category_vals

_CONTRACT_LINE_LOGGER = "odoo.addons.wms_3pl_billing.models.contract_line"


class _ForfaitLegacyCase(common.TransactionCase):
    """Fixtures communes : client, contrat forfait validé, emplacements."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Forfait Legacy", "company_type": "company"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Service Forfait Legacy",
                "type": "service",
                "uom_id": cls.env.ref("uom.product_uom_unit").id,
                **_wms_category_vals(cls.env),
            }
        )
        parent = cls.env.ref("stock.stock_location_stock")
        # Deux emplacements : voir la note de fixtures en tête de module.
        cls.location_a, cls.location_b = cls.env["stock.location"].create(
            [
                {"name": "LEGACY-A", "usage": "internal", "location_id": parent.id},
                {"name": "LEGACY-B", "usage": "internal", "location_id": parent.id},
            ]
        )
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Contrat Forfait Legacy",
                "partner_id": cls.owner.id,
                "company_id": cls.env.company.id,
            }
        )
        cls.contract.action_wms_validate()
        cls.period_start = datetime.date(2026, 5, 1)
        cls.period_end = datetime.date(2026, 5, 31)

    # ── Fixtures ──────────────────────────────────────────────────────────

    def _tariff(self, forfait_threshold=900.0, rate_overflow=220.0):
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 5000.0,
                "forfait_threshold": forfait_threshold,
                "rate_overflow": rate_overflow,
            }
        )
        tariff.action_validate()
        return tariff

    def _line(self):
        return self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.product.id,
                "name": "Forfait 3PL",
                "qty_type": "wms_forfait",
                "quantity": 1.0,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )

    def _snapshot(self, date, qty, snapshot_type, location=None):
        return with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            {
                "date": date,
                "owner_id": self.owner.id,
                "location_id": (location or self.location_a).id,
                "product_id": self.product.id,
                "qty": qty,
                "snapshot_type": snapshot_type,
                "company_id": self.env.company.id,
            }
        )

    def _volume(self, tariff, first=None, last=None):
        return self._line()._wms_legacy_overrun_volume(
            tariff,
            first or self.period_start,
            last or self.period_end,
            self.owner,
        )


@tagged("post_install", "-at_install")
class TestWmsForfaitLegacySnapshotBase(_ForfaitLegacyCase):
    """Assiette du dépassement forfaitaire sans ``wms_forfait_overrun``."""

    def test_daily_row_of_billing_day_stays_out_of_base(self):
        """Le relevé mensuel décide seul, même quand le cron quotidien tourne.

        Le cron quotidien dépose une ligne le jour même du relevé mensuel.
        L'ancien calcul additionnait les deux et facturait 1000 palettes de
        dépassement là où le client en détenait 950.
        """
        tariff = self._tariff(forfait_threshold=900.0)
        self._snapshot(self.period_end, 950.0, "monthly", self.location_a)
        self._snapshot(self.period_end, 950.0, "daily", self.location_b)
        self.assertAlmostEqual(self._volume(tariff), 50.0, places=2)

    def test_only_latest_monthly_date_counts_on_long_period(self):
        """Période trimestrielle : seul le relevé mensuel le plus récent compte.

        ``recurring_rule_type`` vient d'OCA ``contract`` et autorise le
        trimestre : un simple filtre ``snapshot_type = monthly`` aurait
        ré-additionné trois relevés, même erreur de grandeur en plus petit.
        """
        tariff = self._tariff(forfait_threshold=900.0)
        self._snapshot(datetime.date(2026, 4, 30), 500.0, "monthly")
        self._snapshot(datetime.date(2026, 5, 31), 700.0, "monthly")
        self._snapshot(datetime.date(2026, 6, 30), 950.0, "monthly")
        volume = self._volume(
            tariff, datetime.date(2026, 4, 1), datetime.date(2026, 6, 30)
        )
        self.assertAlmostEqual(volume, 50.0, places=2)

    def test_monthly_statement_sums_all_its_own_lines(self):
        """Un relevé est un ensemble de lignes : celles de SA date s'additionnent."""
        tariff = self._tariff(forfait_threshold=900.0)
        self._snapshot(self.period_end, 600.0, "monthly", self.location_a)
        self._snapshot(self.period_end, 350.0, "monthly", self.location_b)
        self.assertAlmostEqual(self._volume(tariff), 50.0, places=2)

    def test_manual_row_stays_out_of_base(self):
        """Une ligne ``manual`` est une édition à la demande, pas une assiette."""
        tariff = self._tariff(forfait_threshold=900.0)
        self._snapshot(self.period_end, 950.0, "monthly", self.location_a)
        self._snapshot(self.period_end, 600.0, "manual", self.location_b)
        self.assertAlmostEqual(self._volume(tariff), 50.0, places=2)

    def test_period_without_monthly_snapshot_yields_zero_and_logs(self):
        """Sans relevé mensuel : volume nul et trace, jamais une assiette partielle.

        Facturer les seules lignes quotidiennes présentes reviendrait à
        facturer sur une base incomplète sans que personne ne le sache.

        Le niveau est passé en entier, jamais par son nom : Odoo exécute
        ``logging.addLevelName(25, "INFO")`` pour son niveau RUNBOT
        (``netsvc``), ce qui fait pointer ``logging._nameToLevel["INFO"]``
        sur 25 — ``assertLogs(level="INFO")`` laisserait alors filer les
        vrais ``logger.info()`` (20) sans rien signaler.
        """
        tariff = self._tariff(forfait_threshold=900.0)
        self._snapshot(datetime.date(2026, 5, 15), 950.0, "daily", self.location_a)
        self._snapshot(datetime.date(2026, 5, 31), 1200.0, "daily", self.location_b)
        with self.assertLogs(_CONTRACT_LINE_LOGGER, level=logging.WARNING) as captured:
            volume = self._volume(tariff)
        self.assertAlmostEqual(volume, 0.0, places=2)
        self.assertTrue(
            any("relevé mensuel" in message for message in captured.output),
            "le relevé mensuel manquant doit être tracé : %s" % captured.output,
        )

    def test_daily_and_monthly_on_the_same_key_count_once(self):
        """La configuration de production : même date, même emplacement, deux types.

        C'est ce que TASK-100 a rendu possible en élargissant la clé
        d'unicité, et c'est la raison d'être de cette tâche : sans filtre
        de type, le dernier jour du mois est compté deux fois. Les autres
        tests séparent les emplacements par lisibilité ; celui-ci ne
        sépare rien, pour qu'aucune différence de clé ne puisse expliquer
        le résultat à la place du filtre de type.
        """
        tariff = self._tariff(forfait_threshold=900.0)
        self._snapshot(self.period_end, 950.0, "monthly", self.location_a)
        self._snapshot(self.period_end, 1200.0, "daily", self.location_a)
        self.assertAlmostEqual(self._volume(tariff), 50.0, places=2)

    def test_overrun_insurance_basis_follows_the_monthly_statement(self):
        """La couverture RISK-OVR boit à la même source, et elle est corrigée aussi.

        ``_wms_retained_overrun_pallets`` est le second appelant de
        ``_wms_legacy_overrun_volume`` : la couverture du risque sur
        dépassement est une **deuxième** ligne de facture nourrie par la
        même assiette. Le correctif la change donc elle aussi, et ce test
        est ce qui l'établit plutôt que de le supposer.

        Le test ne vaut que dans la configuration qu'il décrit — un
        déploiement sans ``wms_forfait_overrun``, celui-là même où le
        calcul historique est vivant. Ailleurs, l'aiguillage prend la voie
        des épisodes, et c'est ``TestWmsForfaitDispatchUnchanged`` qui le
        prouve.
        """
        if "wms.overrun.episode" in self.env:
            self.skipTest(
                "wms_forfait_overrun est installé — l'aiguillage prend la voie "
                "des épisodes, et le repli historique n'est pas atteignable ici."
            )
        tariff = self._tariff(forfait_threshold=900.0)
        self._snapshot(self.period_end, 950.0, "monthly", self.location_a)
        self._snapshot(self.period_end, 1200.0, "daily", self.location_a)
        pallets, episodes = self._line()._wms_retained_overrun_pallets(
            tariff, self.period_start, self.period_end, self.owner
        )
        self.assertAlmostEqual(pallets, 50.0, places=2)
        self.assertIsNone(episodes)

    def test_overflow_amount_uses_the_monthly_base(self):
        """Le montant facturé suit l'assiette corrigée, pas la somme de la période."""
        tariff = self._tariff(forfait_threshold=900.0, rate_overflow=220.0)
        self._snapshot(self.period_end, 950.0, "monthly", self.location_a)
        self._snapshot(self.period_end, 950.0, "daily", self.location_b)
        overflow = self._line()._wms_forfait_overflow_legacy(
            tariff, self.period_start, self.period_end, self.owner
        )
        self.assertAlmostEqual(overflow, 11000.0, places=2)


@tagged("post_install", "-at_install")
class TestWmsForfaitDispatchUnchanged(_ForfaitLegacyCase):
    """Non-régression : ``wms_forfait_overrun`` installé garde la voie moderne.

    Garde-fou, pas preuve : ce test passe déjà avant le correctif. Il
    protège la frontière que TASK-057 a posée — corriger l'assiette du
    repli ne doit pas détourner le dispatch de
    ``_wms_forfait_overflow_episodes``.
    """

    def test_episodes_path_taken_when_module_installed(self):
        if "wms.overrun.episode" not in self.env:
            self.skipTest(
                "wms_forfait_overrun n'est pas installé — le dispatch ne peut "
                "pas être observé dans cette exécution."
            )
        tariff = self._tariff(forfait_threshold=900.0)
        # Une assiette « historique » volontairement non nulle : si le
        # dispatch se trompait de voie, le sentinel ne serait pas rendu.
        self._snapshot(self.period_end, 950.0, "monthly", self.location_a)
        line = self._line()
        contract_line = type(line)
        with (
            patch.object(
                contract_line, "_wms_forfait_overflow_episodes", return_value=1234.0
            ) as episodes,
            patch.object(contract_line, "_wms_legacy_overrun_volume") as legacy,
        ):
            amount = line._wms_forfait_overflow(
                tariff, self.period_start, self.period_end, self.owner
            )
        self.assertAlmostEqual(amount, 1234.0, places=2)
        episodes.assert_called_once()
        legacy.assert_not_called()
