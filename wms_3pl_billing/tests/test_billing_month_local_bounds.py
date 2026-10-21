# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le mois facturé se borne en jours du fuseau métier de la société.

Les bornes de la période — quelles palettes entrent dans l'assiette, quelles
réceptions dans la couverture du risque, de quel mois est un élément arrivé
en retard — se calculaient en jours UTC : dans un fuseau en avance sur UTC,
une palette reçue le 1er octobre à 00:30 heure locale l'était le 30 septembre
à 23:30 UTC, et septembre la facturait. Elles suivent désormais le fuseau du
relevé de fin de mois (``wms.stock.snapshot._wms_snapshot_tz``).

Casablanca est à UTC+0 depuis le 20 septembre 2026 (tzdata 2026) : la preuve
se fait à Lagos (UTC+1, sans heure d'été).
"""
import datetime

from odoo.tests import tagged

from .common_received_pallets import create_received_pallets
from .test_billing_from_arrival import BillingFromArrivalCase

SEPTEMBER = (datetime.date(2026, 9, 1), datetime.date(2026, 9, 30))
OCTOBER = (datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))
# 1er octobre 00:30 à Lagos, et 30 septembre 23:30 à Lagos, en UTC naïf.
EARLY_OCTOBER_LAGOS = datetime.datetime(2026, 9, 30, 23, 30)
LATE_SEPTEMBER_LAGOS = datetime.datetime(2026, 9, 30, 22, 30)


@tagged("post_install", "-at_install")
class TestBillingMonthLocalBounds(BillingFromArrivalCase):
    def setUp(self):
        super().setUp()
        company = self.env.company
        company.partner_id.tz = "Africa/Lagos"
        if "wms_closing_tz" in company._fields:
            company.wms_closing_tz = "Africa/Lagos"
        self.early_october = self._received(EARLY_OCTOBER_LAGOS, 10000.0)
        self.late_september = self._received(LATE_SEPTEMBER_LAGOS, 20000.0)

    def _received(self, reception_datetime, declared_value):
        return create_received_pallets(
            self.env["wms.pallet"],
            [self._pallet_vals(reception_datetime, declared_value)],
        )

    def test_period_bounds_are_the_local_days(self):
        bounds = self.env["wms.billing.stock.basis"]._wms_period_bounds(
            *OCTOBER, self.env.company
        )
        self.assertEqual(
            bounds,
            (
                datetime.datetime(2026, 9, 30, 23, 0),
                datetime.datetime(2026, 10, 31, 22, 59, 59),
            ),
        )

    def test_storage_basis_follows_the_local_month(self):
        """Reçue le 1er octobre à 00:30 : une entrée d'octobre, absente de
        septembre ; reçue le 30 septembre à 23:30 : dans septembre."""
        self._qty(self.storage_line, SEPTEMBER)
        self.assertEqual(self._basis(SEPTEMBER).pallet_id, self.late_september)

        self._qty(self.storage_line, OCTOBER)
        october = self._basis(OCTOBER)
        self.assertEqual(october.pallet_id, self.early_october | self.late_september)
        reasons = {row.pallet_id: row.reason for row in october}
        self.assertEqual(reasons[self.early_october], "receipt")
        self.assertEqual(reasons[self.late_september], "initial")

    def test_risk_coverage_follows_the_local_month(self):
        """0,17 % de 20 000 en septembre, de 10 000 en octobre."""
        self.assertAlmostEqual(
            self._qty(self.insurance_line, SEPTEMBER), 34.0, places=2
        )
        self.assertAlmostEqual(self._qty(self.insurance_line, OCTOBER), 17.0, places=2)

    def test_late_coverage_is_dated_of_its_local_month(self):
        """Non facturées avant novembre : chacune dans son mois local."""
        months = self.insurance_line._wms_late_months(datetime.date(2026, 11, 1))
        self.assertEqual(
            [(month, round(amount, 2)) for month, amount in months],
            [(SEPTEMBER[0], 34.0), (OCTOBER[0], 17.0)],
        )
