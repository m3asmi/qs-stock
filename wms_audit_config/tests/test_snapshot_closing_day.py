# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Le relevé prend sa date dans le fuseau de clôture, comme sa borne.

``wms_stock_snapshot`` date ses relevés et en fixe la borne
(``_wms_snapshot_cutoff``) dans ``_wms_snapshot_tz``, le fuseau du partenaire
de la société ; ce module le remplace par le fuseau de clôture. Si la date
suivait un autre fuseau que la borne, un relevé mensuel pourrait être pris
avant la fin de sa période. Le fuseau de clôture est ici en avance sur celui du
partenaire (Asia/Dubai, UTC+4 sans heure d'été, contre UTC) pour que l'écart
se voie.
"""
import datetime

from freezegun import freeze_time

from odoo.tests.common import TransactionCase

# 1er juin, 1 h à Dubaï ; encore le 31 mai en UTC.
APRES_MINUIT_CLOTURE = "2026-05-31 21:00:00"


class TestSnapshotClosingDay(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.partner_id.tz = "UTC"
        cls.company.wms_closing_tz = "Asia/Dubai"
        cls.Snapshot = cls.env["wms.stock.snapshot"]

    def test_le_jour_du_releve_est_celui_du_fuseau_de_cloture(self):
        with freeze_time(APRES_MINUIT_CLOTURE):
            self.assertEqual(
                self.Snapshot._wms_snapshot_today(), datetime.date(2026, 6, 1)
            )

    def test_la_borne_suit_le_fuseau_de_cloture(self):
        """Fin du 31 mai à Dubaï (UTC+4) : 19:59:59 UTC, pas 23:59:59."""
        self.assertEqual(
            self.Snapshot._wms_snapshot_cutoff(datetime.date(2026, 5, 31)),
            datetime.datetime(2026, 5, 31, 19, 59, 59),
        )

    def test_le_releve_mensuel_du_1er_date_le_mois_clos(self):
        # Le relevé tourne pour chaque société qui a un stock ; une autre
        # société de la base date le sien dans son propre fuseau.
        dates = []

        def espion(soi, snapshot_date, snapshot_type="monthly"):
            if soi.env.company == self.company:
                dates.append(snapshot_date)
            return 0

        self.patch(type(self.Snapshot), "_create_snapshot", espion)
        with freeze_time(APRES_MINUIT_CLOTURE):
            self.Snapshot.action_run_monthly_snapshot()
        self.assertEqual(dates, [datetime.date(2026, 5, 31)])
