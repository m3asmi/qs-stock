# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
import datetime

import pytz

from odoo.tests.common import TransactionCase

#: Deux fuseaux volontairement éloignés. Casablanca est le site logistique
#: réel ; Kiritimati (UTC+14) rend visible toute retombée sur un UTC implicite,
#: qu'un fuseau proche de UTC masquerait.
TIMEZONES = ("Africa/Casablanca", "Pacific/Kiritimati")


class TestBusinessDay(TransactionCase):
    """FLOW-094 — la frontière du jour métier est nette (INV-135).

    Janvier est choisi à dessein : le Maroc suspend UTC+1 pendant le Ramadan
    (mi-février à mi-mars 2026), et un test posé sur ces semaines mesurerait
    une transition de fuseau au lieu de la frontière de journée.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company

    def _stored_utc(self, tz_name, year, month, day, hour, minute):
        """Horodatage tel qu'Odoo le stocke (UTC naïf) pour une heure locale."""
        local = pytz.timezone(tz_name).localize(
            datetime.datetime(year, month, day, hour, minute)
        )
        return local.astimezone(pytz.utc).replace(tzinfo=None)

    def test_midnight_splits_two_days(self):
        """23 h 50 le 30 et 00 h 10 le 31 tombent dans deux jours distincts."""
        for tz_name in TIMEZONES:
            with self.subTest(timezone=tz_name):
                self.company.wms_closing_tz = tz_name
                before = self._stored_utc(tz_name, 2026, 1, 30, 23, 50)
                after = self._stored_utc(tz_name, 2026, 1, 31, 0, 10)

                self.assertEqual(
                    self.company.wms_business_day(before),
                    datetime.date(2026, 1, 30),
                )
                self.assertEqual(
                    self.company.wms_business_day(after),
                    datetime.date(2026, 1, 31),
                )

    def test_utc_would_group_them_wrongly(self):
        """Chemin d'erreur (fin de mois) : découper sur l'UTC brut fusionne les jours.

        À Kiritimati, 00 h 10 le 31 est encore le 30 en UTC. Un module qui
        prendrait `timestamp.date()` rattacherait cette réception à la veille
        et décalerait la `Règle fin de mois` d'un jour.
        """
        self.company.wms_closing_tz = "Pacific/Kiritimati"
        after = self._stored_utc("Pacific/Kiritimati", 2026, 1, 31, 0, 10)

        self.assertEqual(after.date(), datetime.date(2026, 1, 30))
        self.assertEqual(
            self.company.wms_business_day(after), datetime.date(2026, 1, 31)
        )

    def test_falls_back_on_company_timezone(self):
        """Un fuseau de clôture absent retombe sur celui de la société."""
        self.company.wms_closing_tz = False
        self.company.partner_id.tz = "Pacific/Kiritimati"

        self.assertEqual(
            self.company._wms_resolve_closing_tz(), "Pacific/Kiritimati"
        )

    def test_never_falls_back_on_implicit_utc(self):
        """Le fuseau société prime sur UTC tant qu'il est renseigné."""
        self.company.wms_closing_tz = False
        self.company.partner_id.tz = "Africa/Casablanca"

        self.assertNotEqual(self.company._wms_resolve_closing_tz(), "UTC")

    def test_accepts_string_and_date(self):
        """Une représentation texte est convertie ; une date ressort inchangée."""
        self.company.wms_closing_tz = "Africa/Casablanca"

        self.assertEqual(
            self.company.wms_business_day("2026-01-30 23:50:00"),
            datetime.date(2026, 1, 31),
        )
        self.assertEqual(
            self.company.wms_business_day(datetime.date(2026, 1, 30)),
            datetime.date(2026, 1, 30),
        )

    def test_rejects_unsupported_type(self):
        """Un type inattendu échoue franchement plutôt que silencieusement."""
        with self.assertRaises(TypeError):
            self.company.wms_business_day(1738280000)
