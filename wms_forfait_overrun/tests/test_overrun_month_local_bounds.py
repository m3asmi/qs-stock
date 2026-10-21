# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le mois du dépassement se borne en jours du fuseau métier de la société.

Un épisode se facture au mois de ses 48 heures. Les bornes de ce mois — pour
la facture ordinaire, le recalcul d'un mois ouvert et la complétude de sa
série — se calculaient en jours UTC : dans un fuseau en avance sur UTC, un
épisode qualifié le 1er août à 00:00 heure locale l'était le 31 juillet à
23:00 UTC, et juillet le facturait. Elles suivent désormais le fuseau du
relevé de fin de mois, comme ``wms_3pl_billing``
(``wms.billing.stock.basis._wms_period_bounds``).

Les relevés sont horaires, à l'heure pleine UTC : la première heure locale du
1er août à Lagos (UTC+1, sans heure d'été) est le relevé de 23:00 UTC le
31 juillet.
"""

from datetime import date, datetime, timedelta

from odoo.tests import tagged

from .test_overrun_episode import TestWmsOverrunEpisodeBase

JULY = (date(2026, 7, 1), date(2026, 7, 31))
AUGUST = (date(2026, 8, 1), date(2026, 8, 31))
CONTRACT_START = "2026-07-20"
# Première heure couverte par le contrat, en UTC naïf : minuit à Lagos quand
# la couverture suit le jour métier (``wms_audit_config``), minuit UTC sinon.
CONTRACT_FIRST_HOURS = (datetime(2026, 7, 19, 23, 0), datetime(2026, 7, 20, 0, 0))
SERIES_END = datetime(2026, 8, 31, 23, 0)  # dernière heure de la série, UTC
# 1er août 00:00 et 31 juillet 23:00 à Lagos, en UTC naïf.
FIRST_LOCAL_HOUR_OF_AUGUST = datetime(2026, 7, 31, 23, 0)
LAST_LOCAL_HOUR_OF_JULY = datetime(2026, 7, 31, 22, 0)
RUN_HOURS = 60


@tagged("post_install", "-at_install")
class TestOverrunMonthLocalBounds(TestWmsOverrunEpisodeBase):
    def setUp(self):
        super().setUp()
        company = self.env.company
        company.partner_id.tz = "Africa/Lagos"
        if "wms_closing_tz" in company._fields:
            company.wms_closing_tz = "Africa/Lagos"

    def _owner_qualified_at(self, name, qualified_at):
        """Un dépassement de 200 sur 60 heures, qualifié (48 heures) à
        ``qualified_at``, dans une série complète : elle part de la première
        heure que le contrat couvre, selon le jour métier des modules
        installés."""
        owner, contract, _tariff = self._make_owner_with_forfait(
            name, 1000.0, date_start=CONTRACT_START
        )
        series_start = next(
            hour
            for hour in CONTRACT_FIRST_HOURS
            if self.Occupancy._contract_covers_datetime(contract, hour)
        )
        series_hours = int((SERIES_END - series_start).total_seconds() // 3600) + 1
        run_start = qualified_at - timedelta(hours=48)
        offset = int((run_start - series_start).total_seconds() // 3600)
        counts = [0] * offset + [200] * RUN_HOURS
        counts += [0] * (series_hours - len(counts))
        self._hourly_series(owner, contract, series_start, 1000.0, counts)
        return owner, contract

    def _billed(self, owner, contract, period):
        volume, _episodes = self.Episode._get_monthly_billable_overrun(
            owner.id, contract.id, *period
        )
        return volume

    def test_first_local_hour_of_the_month_bills_in_that_month(self):
        """Qualifié le 1er août à 00:00 à Lagos : facturé en août, pas en
        juillet."""
        owner, contract = self._owner_qualified_at(
            "Client Lagos Août", FIRST_LOCAL_HOUR_OF_AUGUST
        )
        self.assertEqual(self._billed(owner, contract, JULY), 0)
        self.assertEqual(self._billed(owner, contract, AUGUST), 200)

    def test_last_local_hour_of_the_month_bills_in_that_month(self):
        """Qualifié le 31 juillet à 23:00 à Lagos : facturé en juillet."""
        owner, contract = self._owner_qualified_at(
            "Client Lagos Juillet", LAST_LOCAL_HOUR_OF_JULY
        )
        self.assertEqual(self._billed(owner, contract, JULY), 200)
        self.assertEqual(self._billed(owner, contract, AUGUST), 0)

    def test_open_month_recalculation_follows_the_local_month(self):
        """Le recalcul d'un mois ouvert suit les mêmes bornes."""
        owner, contract = self._owner_qualified_at(
            "Client Lagos Recalcul", FIRST_LOCAL_HOUR_OF_AUGUST
        )
        july, _billed = self.Episode._wms_ideal_overrun(owner.id, contract.id, *JULY)
        august, _billed = self.Episode._wms_ideal_overrun(
            owner.id, contract.id, *AUGUST
        )
        self.assertEqual((july, august), (0, 200))

    def test_open_month_series_is_its_local_month(self):
        """La première heure locale du mois manque : la série du mois ouvert
        n'est pas complète."""
        owner, contract = self._owner_qualified_at(
            "Client Lagos Trou", FIRST_LOCAL_HOUR_OF_AUGUST
        )
        self.Occupancy.search(
            [
                ("contract_id", "=", contract.id),
                ("record_datetime", "=", FIRST_LOCAL_HOUR_OF_AUGUST),
            ]
        ).sudo().unlink()
        deferral = (
            self.env["wms.overrun.deferral"]
            .sudo()
            .create(
                {
                    "contract_id": contract.id,
                    "owner_id": owner.id,
                    "company_id": self.env.company.id,
                    "date_start": AUGUST[0],
                    "date_end": AUGUST[1],
                }
            )
        )
        self.assertFalse(deferral._wms_series_complete())
