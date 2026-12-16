# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Décision du 11 octobre 2026 : une heure manquante dans la série
d'Occupation ne bloque plus la facture. Elle part avec le forfait et sans le
dépassement du mois ; le responsable administratif est prévenu ; le
dépassement de ce mois se facture sur la facture suivante, une fois la série
complète, sur une ligne au nom du mois d'origine.

Sauté sans ``wms_forfait_overrun``, comme les autres tests du dépassement.
"""

import datetime

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools import format_datetime

from ..models._evidence_capability import with_evidence_write_capability
from .test_contract_rate_and_amount_lines import write_legacy_price
from .test_overrun_insurance import TestWmsOverrunInsuranceBase

FEB = datetime.date(2026, 2, 1)
FEB_END = datetime.date(2026, 2, 28)
MAR = datetime.date(2026, 3, 1)
MAR_END = datetime.date(2026, 3, 31)
JAN = datetime.date(2026, 1, 1)
JAN_END = datetime.date(2026, 1, 31)
MAY = datetime.date(2026, 5, 1)
MAY_END = datetime.date(2026, 5, 31)
MAY_START = datetime.datetime(2026, 5, 1)
MAY_GAP = datetime.datetime(2026, 5, 10, 12)
JUN = datetime.date(2026, 6, 1)
JUN_END = datetime.date(2026, 6, 30)
JUL = datetime.date(2026, 7, 1)
JUL_END = datetime.date(2026, 7, 31)
APR = datetime.date(2026, 4, 1)
APR_END = datetime.date(2026, 4, 30)
GAP_HOUR = datetime.datetime(2026, 2, 13, 12, 0, 0)


@tagged("post_install", "-at_install")
class TestOverrunGapDeferral(TestWmsOverrunInsuranceBase):
    def setUp(self):
        super().setUp()
        self.Deferral = self.env["wms.overrun.deferral"]
        self._forfait_tariff()
        self.forfait_line = self._forfait_line()
        self.risk_line = self._overrun_insurance_line()

    def _month_series(self, first, last, block_start, overrun):
        hours = ((last - first).days + 1) * 24
        counts = [0] * hours
        counts[block_start : block_start + 60] = [overrun] * 60
        return self._full_series(
            datetime.datetime.combine(first, datetime.time.min), counts
        )

    def _february_with_gap(self):
        series = self._month_series(FEB, FEB_END, 100, 500)
        series.filtered(lambda r: r.record_datetime == GAP_HOUR).unlink()

    def _backfill_gap(self):
        self._full_series(GAP_HOUR, [0])

    def _invoice(self, first, last):
        return self.env["contract.contract"]._generate_invoice_draft(
            self.contract, first, last
        )

    def _lines(self, move, portion=None, origin=False, code=None):
        return move.invoice_line_ids.filtered(
            lambda line: line.wms_origin_month == origin
            and (portion is None or line.wms_forfait_portion == portion)
            and (code is None or line.wms_billing_code == code)
        )

    def test_episode_frozen_after_a_deferral_ends_at_its_closing_reading(self):
        """Février reporté puis régularisé ; mars finit par 24 relevés en
        dépassement, le 1er avril à minuit est sous le seuil. Avril fige
        l'épisode à ce relevé de clôture : 24 heures, surveillé, comme la
        facturation ordinaire l'aurait classé ; aucun montant ne change."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self._full_series(datetime.datetime(2026, 3, 1), [0] * 720 + [500] * 24)
        march = self._invoice(MAR, MAR_END)
        self.assertFalse(self._lines(march, portion="overrun"))
        self._month_series(APR, APR_END, 0, 0)

        april = self._invoice(APR, APR_END)

        episode = self.Episode.search(
            [
                ("contract_id", "=", self.contract.id),
                ("start_datetime", "=", datetime.datetime(2026, 3, 31)),
            ]
        )
        self.assertEqual(episode.end_datetime, datetime.datetime(2026, 4, 1))
        self.assertEqual((episode.duration_hours, episode.state), (24.0, "watched"))
        self.assertFalse(episode.billed)
        self.assertEqual(self._lines(april, portion="forfait").mapped("price_unit"), [5000.0])
        self.assertFalse(self._lines(april, portion="overrun"))

    def test_gap_month_goes_out_with_forfait_and_without_overrun(self):
        self._february_with_gap()
        move = self._invoice(FEB, FEB_END)

        self.assertTrue(move, "le trou ne bloque plus la facture")
        forfait = self._lines(move, portion="forfait")
        self.assertEqual(forfait.mapped("quantity"), [1.0])
        self.assertEqual(forfait.mapped("price_unit"), [5000.0])
        self.assertFalse(self._lines(move, portion="overrun"))
        self.assertFalse(self._coverage_line(move), "pas de RISK-OVR")
        self.assertFalse(
            self.Episode.search(
                [("contract_id", "=", self.contract.id), ("billed", "=", True)]
            )
        )
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(len(deferral), 1)
        self.assertEqual(deferral.state, "open")
        self.assertEqual(deferral.date_start, FEB)
        self.assertEqual(deferral.first_missing, GAP_HOUR)
        self.assertEqual(deferral.missing_count, 1)

    def test_backfilled_month_is_billed_on_the_next_invoice(self):
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 200, 300)

        move = self._invoice(MAR, MAR_END)

        feb_overrun = self._lines(move, portion="overrun", origin=FEB)
        self.assertEqual(len(feb_overrun), 1)
        # Calculé comme en février : 500 palettes soutenues × 220 DH.
        self.assertAlmostEqual(feb_overrun.quantity, 500 * 220.0)
        self.assertIn("February 2026", feb_overrun.name)
        own_overrun = self._lines(move, portion="overrun")
        self.assertEqual(own_overrun.mapped("quantity"), [300 * 220.0])
        self.assertEqual(self._lines(move, portion="forfait").mapped("price_unit"), [5000.0])
        feb_risk = self._lines(move, origin=FEB, code="RISK-OVR")
        self.assertAlmostEqual(feb_risk.quantity, 850.0, places=2)
        self.assertEqual(feb_risk.wms_surplus_overrun_pallets, 500)
        self.assertAlmostEqual(
            self._lines(move, code="RISK-OVR").quantity, 510.0, places=2
        )

        # Le recalcul de février ne lit ni n'écrit aucun épisode : seul
        # l'épisode de mars est enregistré, facturé sur sa ligne.
        episodes = self.Episode.search(
            [("contract_id", "=", self.contract.id), ("state", "=", "billable")]
        )
        self.assertEqual(episodes.invoice_line_id, own_overrun)
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "regularised")
        self.assertEqual(deferral.volume, 500)
        self.assertEqual(deferral.invoice_line_ids, feb_overrun | feb_risk)
        self.assertAlmostEqual(deferral.billed_overrun, 500 * 220.0)
        self.assertAlmostEqual(deferral.billed_insurance, 850.0, places=2)

    def test_still_missing_keeps_deferral_open_and_bills_next_month(self):
        """Février manque encore : mars, dont la série est complète et qui ne
        commence pas en dépassement, est facturé normalement."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 200, 300)

        move = self._invoice(MAR, MAR_END)

        self.assertFalse(move.invoice_line_ids.filtered("wms_origin_month"))
        self.assertEqual(
            self._lines(move, portion="overrun").mapped("quantity"), [300 * 220.0]
        )
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.date_start, FEB)
        self.assertEqual(deferral.state, "open")
        self.assertEqual(deferral.first_missing, GAP_HOUR)

        mails = self.env["mail.mail"].search([("model", "=", "wms.overrun.deferral")])
        self.assertEqual(self.env["contract.contract"]._wms_notify_overrun_deferrals(), 1)
        new_mail = self.env["mail.mail"].search(
            [("model", "=", "wms.overrun.deferral")]
        ) - mails
        self.assertEqual(len(new_mail), 1)
        self.assertIn(self.contract.name, new_mail.body_html)
        self.assertIn("February 2026", new_mail.body_html)
        company = self.env.company.partner_id
        self.assertIn(
            format_datetime(
                self.env, GAP_HOUR, tz=company.tz or "UTC", dt_format="short",
                lang_code=company.lang,
            ),
            new_mail.body_html,
        )

    def test_backfilled_after_next_month_is_billed_still_bills_the_month(self):
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 200, 300)
        self._invoice(MAR, MAR_END)
        self._backfill_gap()
        self._month_series(datetime.date(2026, 4, 1), datetime.date(2026, 4, 30), 0, 0)

        move = self._invoice(datetime.date(2026, 4, 1), datetime.date(2026, 4, 30))

        feb_overrun = self._lines(move, portion="overrun", origin=FEB)
        self.assertAlmostEqual(feb_overrun.quantity, 500 * 220.0)
        self.assertFalse(self._lines(move, portion="overrun", origin=MAR))
        self.assertFalse(self._lines(move, portion="overrun"))

    def test_quantity_only_invoicing_leaves_the_deferral_open(self):
        """Le bouton OCA calcule les quantités sans lignes reportées : le
        report reste ouvert et part sur la facture de fin de mois suivante."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 200, 300)
        for line in self.forfait_line | self.risk_line:
            line._get_quantity_to_invoice(MAR, MAR_END, MAR_END)
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "open")
        self._month_series(APR, APR_END, 0, 0)

        move = self._invoice(APR, APR_END)

        feb_overrun = self._lines(move, portion="overrun", origin=FEB)
        self.assertAlmostEqual(feb_overrun.quantity, 500 * 220.0)
        self.assertEqual(deferral.state, "regularised")

    def test_invoice_without_the_deferred_overrun_line_leaves_it_open(self):
        """Ligne de forfait annulée, RISK-OVR active : la facture ne porte pas
        le dépassement reporté, le report reste ouvert ; sa couverture ne part
        pas non plus, sans quoi elle repartirait à chaque facture."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 200, 300)
        self.forfait_line.is_canceled = True

        move = self._invoice(MAR, MAR_END)

        self.assertFalse(move.invoice_line_ids.filtered("wms_origin_month"))
        self.assertTrue(self._lines(move, code="RISK-OVR"), "mars reste facturé")
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "open")

    def _may_with_gap_ending_over(self, surplus_value=0.0):
        """Mai : une heure manque le 10 ; ses 24 dernières heures dépassent."""
        series = self._full_series(
            MAY_START, [0] * 720 + [500] * 24, surplus_value=surplus_value
        )
        series.filtered(lambda r: r.record_datetime == MAY_GAP).unlink()
        self._invoice(MAY, MAY_END)

    def test_episode_across_a_deferred_month_is_billed_in_its_48h_month(self):
        """Mai ouvert ; un dépassement couvre les 24 dernières heures de mai et
        25 heures de juin. Les dernières heures de mai sont complètes : juin le
        facture, mois de ses 48 heures. Mai rattrapé n'a rien à régulariser."""
        self._may_with_gap_ending_over()
        self._full_series(datetime.datetime(2026, 6, 1), [500] * 25 + [0] * 695)
        june = self._invoice(JUN, JUN_END)
        self.assertEqual(
            self._lines(june, portion="overrun").mapped("quantity"), [500 * 220.0]
        )
        self._full_series(MAY_GAP, [0])
        self._month_series(JUL, JUL_END, 0, 0)

        move = self._invoice(JUL, JUL_END)

        self.assertFalse(move.invoice_line_ids.filtered("wms_origin_month"))
        may = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual((may.date_start, may.state, may.volume), (MAY, "regularised", 0))

    def test_mid_month_episode_during_an_open_gap_is_billed_in_its_month(self):
        """Mai ouvert. Juin s'ouvre sur l'épisode venu de mai et en a un autre
        au milieu du mois : juin facture le maximum des deux, une fois."""
        self._may_with_gap_ending_over()
        june_counts = [500] * 25 + [0] * 695
        june_counts[200:260] = [300] * 60
        self._full_series(datetime.datetime(2026, 6, 1), june_counts)

        june = self._invoice(JUN, JUN_END)

        self.assertEqual(
            self._lines(june, portion="overrun").mapped("quantity"), [500 * 220.0]
        )
        self._full_series(MAY_GAP, [0])
        self._month_series(JUL, JUL_END, 0, 0)
        move = self._invoice(JUL, JUL_END)
        self.assertFalse(move.invoice_line_ids.filtered("wms_origin_month"))

    def test_a_later_month_backfilled_is_regularised_while_an_older_stays_open(self):
        """(a) Février reste incomplet ; mars, incomplet puis rattrapé, est
        régularisé sur avril sans attendre février."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        march_gap = datetime.datetime(2026, 3, 15, 12)
        series = self._month_series(MAR, MAR_END, 200, 300)
        series.filtered(lambda r: r.record_datetime == march_gap).unlink()
        self._invoice(MAR, MAR_END)
        self._full_series(march_gap, [0])
        self._month_series(APR, APR_END, 0, 0)

        move = self._invoice(APR, APR_END)

        self.assertAlmostEqual(
            self._lines(move, portion="overrun", origin=MAR).quantity, 300 * 220.0
        )
        self.assertFalse(self._lines(move, portion="overrun", origin=FEB))
        states = self.Deferral.search(
            [("contract_id", "=", self.contract.id)], order="date_start"
        ).mapped("state")
        self.assertEqual(states, ["open", "regularised"])

    def test_month_opening_over_after_an_open_month_ending_under_is_billed(self):
        """(b) Février ouvert mais fini sous le seuil ; mars s'ouvre sur 60
        heures de dépassement : facturé sur mars."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 0, 500)

        move = self._invoice(MAR, MAR_END)

        self.assertEqual(
            self._lines(move, portion="overrun").mapped("quantity"), [500 * 220.0]
        )

    def test_gap_inside_the_opening_run_defers_the_month(self):
        """(c) Février ouvert ; une heure manque dans l'épisode qui ouvre mars :
        mars est ouvert à son tour, sans dépassement."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        series = self._month_series(MAR, MAR_END, 0, 500)
        hole = datetime.datetime(2026, 3, 1, 10)
        series.filtered(lambda r: r.record_datetime == hole).unlink()

        move = self._invoice(MAR, MAR_END)

        self.assertFalse(self._lines(move, portion="overrun"))
        march = self.Deferral.search(
            [("contract_id", "=", self.contract.id), ("date_start", "=", MAR)]
        )
        self.assertEqual((march.state, march.first_missing), ("open", hole))

    def test_old_open_episode_does_not_carry_a_gap_into_a_complete_month(self):
        """(d) Un court épisode reste ouvert à la fin de janvier, février est
        incomplet : mars, complet, facture son propre épisode."""
        jan_counts = [0] * (31 * 24)
        jan_counts[-4:] = [500] * 4
        self._full_series(datetime.datetime(2026, 1, 1), jan_counts)
        self._invoice(JAN, JAN_END)
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 200, 300)

        move = self._invoice(MAR, MAR_END)

        self.assertEqual(
            self._lines(move, portion="overrun").mapped("quantity"), [300 * 220.0]
        )

    def test_regularised_risk_coverage_totals_the_complete_series_charge(self):
        """(e) Valeur du surplus déclarée : la couverture facturée sur juin et
        juillet est celle de la série complète, une fois (1 000 000 × 0,17 %)."""
        self._may_with_gap_ending_over(surplus_value=1000000.0)
        self._full_series(
            datetime.datetime(2026, 6, 1),
            [500] * 25 + [0] * 695,
            surplus_value=1000000.0,
        )
        june = self._invoice(JUN, JUN_END)
        self._full_series(MAY_GAP, [0])
        self._month_series(JUL, JUL_END, 0, 0)
        july = self._invoice(JUL, JUL_END)

        coverage = self._coverage_line(june) | self._coverage_line(july)
        self.assertAlmostEqual(sum(coverage.mapped("quantity")), 1700.0, places=2)
        self.assertEqual(coverage.mapped("wms_surplus_basis"), ["real"])

    def test_regularisation_line_is_evidence_and_its_cancel_reopens(self):
        """Round 6, 1 : la ligne qui régularise février est une preuve ; une
        annulation privilégiée rouvre le mois, refacturé ensuite."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 200, 300)
        move = self._invoice(MAR, MAR_END)
        feb_line = self._lines(move, portion="overrun", origin=FEB)
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertIn(feb_line, deferral.invoice_line_ids)
        with self.assertRaises(UserError):
            feb_line.write({"quantity": 1.0})
        with self.assertRaises(UserError):
            move.unlink()

        # A draft never posted cancels like any other: its evidence goes back
        # to the month-end billing.
        move.button_cancel()

        self.assertEqual(deferral.state, "open")
        self._month_series(APR, APR_END, 0, 0)
        april = self._invoice(APR, APR_END)
        self.assertAlmostEqual(
            self._lines(april, portion="overrun", origin=FEB).quantity, 500 * 220.0
        )

    def test_cancelled_regularisation_cannot_be_reset_to_draft(self):
        """Annulée, la facture a rouvert février : la remettre en brouillon le
        facturerait deux fois, elle est refusée même en chemin privilégié."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 0, 0)
        move = self._invoice(MAR, MAR_END)
        with_evidence_write_capability(move).button_cancel()

        with self.assertRaises(UserError):
            with_evidence_write_capability(move).button_draft()
        self.assertEqual(move.state, "cancel")

    def test_reissued_month_billed_normally_closes_its_own_deferral(self):
        """Round 6, 2 : février annulé, rattrapé, refacturé : son report se
        règle sur cette facture, par la même régularisation que les mois
        suivants (ligne au nom de février), et mars ne le refacture pas."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END).button_cancel()
        self._backfill_gap()

        february = self._invoice(FEB, FEB_END)

        self.assertFalse(self._lines(february, portion="overrun"))
        own = self._lines(february, portion="overrun", origin=FEB)
        self.assertEqual(own.mapped("quantity"), [500 * 220.0])
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "regularised")
        self.assertIn(own, deferral.invoice_line_ids)
        self._month_series(MAR, MAR_END, 0, 0)
        march = self._invoice(MAR, MAR_END)
        self.assertFalse(march.invoice_line_ids.filtered("wms_origin_month"))

    def test_run_closing_at_midnight_is_billed_in_the_month_of_its_48th_hour(self):
        """Round 6, 3 : 48 relevés en dépassement finissent mai, le relevé de
        clôture est le 1er juin à minuit : 48 heures, facturé en juin."""
        series = self._full_series(MAY_START, [0] * (29 * 24) + [500] * 48)
        series.filtered(lambda r: r.record_datetime == MAY_GAP).unlink()
        self._invoice(MAY, MAY_END)
        self._month_series(JUN, JUN_END, 0, 0)

        june = self._invoice(JUN, JUN_END)

        self.assertEqual(
            self._lines(june, portion="overrun").mapped("quantity"), [500 * 220.0]
        )

    def test_gap_before_the_run_ending_the_previous_month_is_ignored(self):
        """Round 6, 4 : le 28 février à 1 h manque, mais le 28 à 23 h est sous
        le seuil ; mars s'ouvre sur 60 heures de dépassement : facturé."""
        series = self._month_series(FEB, FEB_END, 100, 500)
        hole = datetime.datetime(2026, 2, 28, 1)
        series.filtered(lambda r: r.record_datetime == hole).unlink()
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 0, 500)

        march = self._invoice(MAR, MAR_END)

        self.assertEqual(
            self._lines(march, portion="overrun").mapped("quantity"), [500 * 220.0]
        )

    def test_missing_last_hour_after_a_low_reading_does_not_defer_next_month(self):
        """Round 7, 1 : le 28 février à 23 h manque, 22 h est sous le seuil, mars
        s'ouvre sous le seuil : l'heure manquante ne peut faire aucun épisode
        de 48 heures, mars est facturé."""
        series = self._month_series(FEB, FEB_END, 100, 500)
        hole = datetime.datetime(2026, 2, 28, 23)
        series.filtered(lambda r: r.record_datetime == hole).unlink()
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 200, 300)

        march = self._invoice(MAR, MAR_END)

        self.assertEqual(
            self._lines(march, portion="overrun").mapped("quantity"), [300 * 220.0]
        )

    def test_month_stays_open_while_its_risk_coverage_is_unpaid(self):
        """Round 7, 2 : la ligne RISK-OVR est annulée avant la régularisation :
        le dépassement de février part, sa couverture non ; le mois reste
        ouvert et signalé, et ne refacture pas le dépassement."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self.risk_line.is_canceled = True
        self._month_series(MAR, MAR_END, 200, 300)

        march = self._invoice(MAR, MAR_END)

        self.assertAlmostEqual(
            self._lines(march, portion="overrun", origin=FEB).quantity, 500 * 220.0
        )
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "open")
        self._month_series(APR, APR_END, 0, 0)
        april = self._invoice(APR, APR_END)
        self.assertFalse(april.invoice_line_ids.filtered("wms_origin_month"))
        self.assertEqual(deferral.state, "open")

    def test_month_without_risk_coverage_bills_none_on_recovery(self):
        """Round 8, 1 : février n'avait pas de RISK-OVR (ligne ajoutée après) :
        sa régularisation n'en facture pas, et le mois se clôt."""
        self.risk_line.is_canceled = True
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self.risk_line.is_canceled = False
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 0, 0)

        march = self._invoice(MAR, MAR_END)

        self.assertTrue(self._lines(march, portion="overrun", origin=FEB))
        self.assertFalse(self._lines(march, origin=FEB, code="RISK-OVR"))
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "regularised")

    def test_missing_hours_before_the_month_defer_a_boundary_episode(self):
        """Round 8, 2 : les 49 dernières heures de février manquent ; mars
        s'ouvre sous le seuil. Rattrapées, elles portent 48 heures de
        dépassement closes le 1er mars à minuit : facturées sur mars,
        régularisé en avril."""
        self._full_series(datetime.datetime(2026, 2, 1), [0] * 623)
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 0, 0)
        march = self._invoice(MAR, MAR_END)
        self.assertTrue(
            self.Deferral.search(
                [("contract_id", "=", self.contract.id), ("date_start", "=", MAR)]
            )
        )
        self._full_series(
            datetime.datetime(2026, 2, 1) + datetime.timedelta(hours=623),
            [0] + [500] * 48,
        )
        self._month_series(APR, APR_END, 0, 0)

        april = self._invoice(APR, APR_END)

        self.assertFalse(self._lines(march, portion="overrun"))
        self.assertAlmostEqual(
            self._lines(april, portion="overrun", origin=MAR).quantity, 500 * 220.0
        )
        self.assertFalse(self._lines(april, portion="overrun", origin=FEB))

    def test_settlement_is_counted_in_line_quantities(self):
        """Round 9, 1 : prix unitaire 0,5 et taxe incluse dans le prix : la
        régularisation facturée en entier clôt le mois, rien ne repart."""
        tax = self.env["account.tax"].create(
            {
                "name": "TVA 20 % incluse",
                "amount": 20.0,
                "type_tax_use": "sale",
                "price_include_override": "tax_included",
            }
        )
        self.billing_product.taxes_id = tax
        # Des lignes enregistrées avant la règle du prix 1.
        write_legacy_price(self.forfait_line | self.risk_line, 0.5)
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 0, 0)

        march = self._invoice(MAR, MAR_END)

        self.assertAlmostEqual(
            self._lines(march, portion="overrun", origin=FEB).quantity, 500 * 220.0
        )
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "regularised")
        self._month_series(APR, APR_END, 0, 0)
        april = self._invoice(APR, APR_END)
        self.assertFalse(april.invoice_line_ids.filtered("wms_origin_month"))

    def test_reissued_month_stays_open_while_its_risk_coverage_is_unpaid(self):
        """Round 9, 2 : février annulé, rattrapé, ligne RISK-OVR annulée, puis
        refacturé : le dépassement part, la couverture non, le mois reste
        ouvert."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END).button_cancel()
        self._backfill_gap()
        self.risk_line.is_canceled = True

        february = self._invoice(FEB, FEB_END)

        self.assertAlmostEqual(
            sum(self._lines(february, portion="overrun", origin=FEB).mapped("quantity"))
            + sum(self._lines(february, portion="overrun").mapped("quantity")),
            500 * 220.0,
        )
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "open")

    def test_reissue_after_a_later_month_billed_an_episode_bills_the_month(self):
        """Round 9, 3 : février annulé et incomplet, mars facture son épisode,
        puis février rattrapé est refacturé : son dépassement part."""
        self._february_with_gap()
        self._invoice(FEB, FEB_END).button_cancel()
        self._month_series(MAR, MAR_END, 200, 300)
        self._invoice(MAR, MAR_END)
        self._backfill_gap()

        february = self._invoice(FEB, FEB_END)

        billed = self._lines(february, portion="overrun", origin=FEB) | self._lines(
            february, portion="overrun"
        )
        self.assertAlmostEqual(sum(billed.mapped("quantity")), 500 * 220.0)
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "regularised")

    def test_contract_hours_missing_before_any_own_reading_are_expected(self):
        """Round 10, 1 : le contrat couvre février, tous ses relevés de février
        manquent ; la société relevait déjà (un autre client). Mars, complet,
        s'ouvre sous le seuil : il attend février. Rattrapé avec 48 heures de
        dépassement closes le 1er mars à minuit, il est facturé en mars."""
        self.contract.wms_date_start = FEB
        other = self.env["res.partner"].create({"name": "Autre client relevé"})
        other_contract = self.env["contract.contract"].create(
            {
                "name": "Contrat autre client",
                "partner_id": other.id,
                "company_id": self.env.company.id,
                "date_start": JAN,
            }
        )
        self._full_series(
            datetime.datetime(2026, 1, 31, 23), [0], owner=other, contract=other_contract
        )
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 0, 0)
        march = self._invoice(MAR, MAR_END)
        self.assertTrue(
            self.Deferral.search(
                [("contract_id", "=", self.contract.id), ("date_start", "=", MAR)]
            )
        )
        self._full_series(datetime.datetime(2026, 2, 1), [0] * 624 + [500] * 48)
        self._month_series(APR, APR_END, 0, 0)

        april = self._invoice(APR, APR_END)

        self.assertFalse(self._lines(march, portion="overrun"))
        self.assertAlmostEqual(
            self._lines(april, portion="overrun", origin=MAR).quantity, 500 * 220.0
        )

    def test_gap_after_a_run_qualified_in_the_previous_month_is_ignored(self):
        """Round 10, 2 : 48 relevés en dépassement finissent le 28 février à
        22 h, 23 h manque. Quelle que soit cette heure, l'épisode atteint ses
        48 heures en février : mars, complet, est facturé."""
        self._full_series(datetime.datetime(2026, 2, 1), [0] * 623 + [500] * 48)
        self._invoice(FEB, FEB_END)
        self._month_series(MAR, MAR_END, 200, 300)

        march = self._invoice(MAR, MAR_END)

        self.assertEqual(
            self._lines(march, portion="overrun").mapped("quantity"), [300 * 220.0]
        )

    def test_ended_contract_closes_a_deferral_without_overrun(self):
        Contract = self.env["contract.contract"]
        period_start = Contract._wms_billing_period()[0]
        last = period_start - datetime.timedelta(days=1)
        first = last.replace(day=1)
        self.contract.wms_date_end = last
        series = self._month_series(first, last, 0, 0)
        missing = datetime.datetime.combine(first, datetime.time(12))
        series.filtered(lambda r: r.record_datetime == missing).unlink()
        self._invoice(first, last)
        self._full_series(missing, [0])

        Contract.action_wms_billing_month_end()

        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        self.assertEqual(deferral.state, "regularised")

    def test_ended_contract_recovers_its_deferred_overrun(self):
        Contract = self.env["contract.contract"]
        period_start = Contract._wms_billing_period()[0]
        last = period_start - datetime.timedelta(days=1)
        first = last.replace(day=1)
        self.contract.wms_date_end = last
        series = self._month_series(first, last, 100, 500)
        missing = datetime.datetime.combine(first, datetime.time(12)) + datetime.timedelta(
            days=12
        )
        series.filtered(lambda r: r.record_datetime == missing).unlink()
        self._invoice(first, last)
        self._full_series(missing, [0])

        Contract.action_wms_billing_month_end()

        move = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", period_start),
            ]
        )
        self.assertEqual(len(move), 1)
        self.assertAlmostEqual(
            self._lines(move, portion="overrun", origin=first).quantity, 500 * 220.0
        )
        self.assertFalse(self._lines(move, portion="forfait"))

    def test_deferred_risk_coverage_keeps_the_rate_of_its_month(self):
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        self.contract.wms_risk_coverage_rate = 0.20
        self._backfill_gap()
        self._month_series(MAR, MAR_END, 200, 300)

        move = self._invoice(MAR, MAR_END)

        feb_risk = self._lines(move, origin=FEB, code="RISK-OVR")
        self.assertAlmostEqual(feb_risk.quantity, 850.0, places=2)
        self.assertAlmostEqual(feb_risk.wms_surplus_rate, 0.17, places=4)
        self.assertAlmostEqual(
            self._lines(move, code="RISK-OVR").quantity, 600.0, places=2
        )

    def test_notification_goes_to_each_company_separately(self):
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        company_b = self.env["res.company"].create({"name": "Société B reports"})
        contract_b = self.env["contract.contract"].create(
            {
                "name": "Contrat société B",
                "partner_id": self.env["res.partner"].create({"name": "Client B"}).id,
                "company_id": company_b.id,
            }
        )
        # Fixture : le report n'est écrit que par la facturation.
        self.Deferral.sudo().create(
            {
                "contract_id": contract_b.id,
                "owner_id": contract_b.partner_id.id,
                "company_id": company_b.id,
                "date_start": FEB,
                "date_end": FEB_END,
                "first_missing": GAP_HOUR,
                "missing_count": 1,
            }
        )
        admins = {}
        for company in (self.env.company, company_b):
            admins[company] = new_test_user(
                self.env,
                login="deferral_admin_%s" % company.id,
                groups="base.group_user,wms_3pl_billing.group_resp_admin",
                company_id=company.id,
                company_ids=[Command.set(company.ids)],
            )
        mails = self.env["mail.mail"].search([("model", "=", "wms.overrun.deferral")])

        notified = self.env["contract.contract"]._wms_notify_overrun_deferrals()

        self.assertEqual(notified, 2)
        new_mails = self.env["mail.mail"].search(
            [("model", "=", "wms.overrun.deferral")]
        ) - mails
        for company, contract, other in (
            (self.env.company, self.contract, contract_b),
            (company_b, contract_b, self.contract),
        ):
            mail = new_mails.filtered(lambda m, c=contract: c.name in m.body_html)
            self.assertEqual(len(mail), 1)
            self.assertNotIn(other.name, mail.body_html)
            self.assertIn(admins[company].partner_id, mail.recipient_ids)
            other_admin = admins[other.company_id].partner_id
            self.assertNotIn(other_admin, mail.recipient_ids)

    def test_month_end_flags_the_gap_once_to_the_admin_manager(self):
        Contract = self.env["contract.contract"]
        period_start = Contract._wms_billing_period()[0]
        series, first, _last = self._full_month_series(
            period_start.year, period_start.month, overrun_block=(24, [200] * 60)
        )
        missing = datetime.datetime.combine(first, datetime.time(13)) + datetime.timedelta(days=4)
        series.filtered(lambda r: r.record_datetime == missing).unlink()
        mails = self.env["mail.mail"].search([("model", "=", "wms.overrun.deferral")])

        result = Contract.action_wms_billing_month_end()

        self.assertEqual(result["error_count"], 0)
        self.assertEqual(result["overrun_deferrals_notified"], 1)
        self.assertTrue(
            self.env["account.move"].search(
                [
                    ("x_wms_contract_id", "=", self.contract.id),
                    ("x_wms_period_start", "=", period_start),
                ]
            )
        )
        new_mail = self.env["mail.mail"].search(
            [("model", "=", "wms.overrun.deferral")]
        ) - mails
        self.assertEqual(len(new_mail), 1)
        self.assertIn(self.contract.name, new_mail.body_html)
        company = self.env.company.partner_id
        self.assertIn(
            format_datetime(
                self.env, missing, tz=company.tz or "UTC", dt_format="short",
                lang_code=company.lang,
            ),
            new_mail.body_html,
        )
        self.assertIn(self.env.user.partner_id, new_mail.recipient_ids)

    def test_deferral_is_read_only_evidence_for_the_admin_manager(self):
        self._february_with_gap()
        self._invoice(FEB, FEB_END)
        deferral = self.Deferral.search([("contract_id", "=", self.contract.id)])
        admin = new_test_user(
            self.env, login="deferral_admin", groups="wms_3pl_billing.group_resp_admin"
        )
        stock_user = new_test_user(
            self.env, login="deferral_stock", groups="stock.group_stock_user"
        )
        self.assertEqual(deferral.with_user(admin).state, "open")
        with self.assertRaises(AccessError):
            deferral.with_user(admin).write({"state": "regularised"})
        with self.assertRaises(AccessError):
            deferral.with_user(stock_user).read(["state"])
