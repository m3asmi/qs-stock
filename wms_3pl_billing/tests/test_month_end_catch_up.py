# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Un mois que la fin de mois n'a pas facturé l'est à l'exécution suivante.

La fin de mois ne facturait que le mois d'avant le jour de l'exécution : si
elle ne tournait pas le 1er août (serveur arrêté) et tournait le 2 septembre,
elle facturait août, et juillet ne l'était jamais, sans erreur ni trace.
Chaque contrat facture désormais, du plus ancien au plus récent, les mois
écoulés depuis le dernier qu'elle a traité pour lui, au plus
``_WMS_MONTH_END_CATCH_UP_MAX`` par exécution.
"""
import datetime

from freezegun import freeze_time

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import format_date

from odoo.addons.wms_3pl_billing.models._evidence_capability import (
    with_evidence_write_capability,
)

from .test_service_accessoire import ServiceAccessoireMixin

JUNE = datetime.date(2026, 6, 1)
JULY = datetime.date(2026, 7, 1)
AUGUST = datetime.date(2026, 8, 1)
SEPTEMBER = datetime.date(2026, 9, 1)
OCTOBER = datetime.date(2026, 10, 1)
NOVEMBER = datetime.date(2026, 11, 1)


@tagged("post_install", "-at_install")
class TestMonthEndCatchUp(ServiceAccessoireMixin):
    def setUp(self):
        super().setUp()
        self.Contract = self.env["contract.contract"]
        self.env["ir.config_parameter"].sudo().set_str(
            self.Contract.MONTH_END_RECIPIENTS_PARAM, ""
        )
        self._validate_and_confirm()

    def _run(self, day):
        """La fin de mois lancée le ``day`` à 10:00 UTC."""
        with freeze_time("%s 10:00:00" % day):
            return self.Contract.action_wms_billing_month_end()

    def _billed_months(self, contract=None):
        """Les mois facturés au contrat, dans l'ordre de création des factures."""
        return (
            self.env["account.move"]
            .search(
                [
                    ("x_wms_contract_id", "=", (contract or self.contract).id),
                    ("state", "!=", "cancel"),
                ],
                order="id",
            )
            .mapped("x_wms_period_start")
        )

    def test_missed_month_is_billed_before_the_elapsed_month(self):
        """Juin facturé le 1er juillet ; le 1er août manqué, le 2 septembre
        facture juillet puis août."""
        self._run("2026-07-01")
        result = self._run("2026-09-02")

        self.assertEqual((result["created_count"], result["error_count"]), (2, 0))
        self.assertEqual(self._billed_months(), [JUNE, JULY, AUGUST])
        july = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        )
        self.assertEqual(july.x_wms_period_end, datetime.date(2026, 7, 31))
        self.assertEqual(july.invoice_line_ids.quantity, 21.0)

    def test_no_missed_month_bills_the_elapsed_month_only(self):
        self._run("2026-07-01")
        result = self._run("2026-08-01")

        self.assertEqual((result["created_count"], result["error_count"]), (1, 0))
        self.assertEqual(self._billed_months(), [JUNE, JULY])
        # Le progrès est celui du contrat : les dates d'OCA ne bougent pas.
        self.assertEqual(
            self.contract.x_wms_month_end_done_until, datetime.date(2026, 7, 31)
        )
        self.assertFalse(self.line.last_date_invoiced)

    def test_progress_cannot_be_forged(self):
        """Seule la fin de mois pose le progrès : ni l'écriture, ni la
        création, ni un défaut de contexte ou enregistré (ir.default)."""
        forged = {"x_wms_month_end_done_until": "2099-12-31"}
        partner = {"name": "Forged", "partner_id": self.contract.partner_id.id}
        with self.assertRaisesRegex(UserError, "Only the month-end"):
            self.contract.write(forged)
        with self.assertRaisesRegex(UserError, "Only the month-end"):
            self.Contract.create(dict(partner, **forged))
        with self.assertRaisesRegex(UserError, "Only the month-end"):
            self.Contract.with_context(
                default_x_wms_month_end_done_until="2099-12-31"
            ).create(partner)
        self.assertFalse(self.Contract.create(partner).x_wms_month_end_done_until)
        self.env["ir.default"].set(
            "contract.contract", "x_wms_month_end_done_until", "2099-12-31"
        )
        with self.assertRaisesRegex(UserError, "Only the month-end"):
            self.Contract.create(partner)

    def test_a_contract_never_billed_is_not_billed_back(self):
        """Sans mois déjà traité, la fin de mois ne facture que le mois révolu,
        comme avant : elle ne remonte pas jusqu'au début du contrat."""
        result = self._run("2026-09-02")

        self.assertEqual(result["created_count"], 1)
        self.assertEqual(self._billed_months(), [AUGUST])

    def test_catch_up_is_capped_and_resumes_at_the_next_run(self):
        """Quatre mois en retard : les trois plus anciens, l'avertissement
        nomme le contrat ; octobre attend l'exécution suivante."""
        self._run("2026-07-01")
        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with self.assertLogs(logger, "WARNING") as logs:
            result = self._run("2026-11-02")

        self.assertEqual(result["created_count"], 3)
        self.assertEqual(self._billed_months(), [JUNE, JULY, AUGUST, SEPTEMBER])
        self.assertTrue(
            any(
                self.contract.name in line and "2026-10-01" in line
                for line in logs.output
            ),
            logs.output,
        )

        result = self._run("2026-11-02")
        self.assertEqual(result["created_count"], 1)
        self.assertEqual(
            self._billed_months(), [JUNE, JULY, AUGUST, SEPTEMBER, OCTOBER]
        )

    def test_second_run_the_same_day_bills_nothing(self):
        self._run("2026-07-01")
        self._run("2026-09-02")

        result = self._run("2026-09-02")

        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))
        self.assertEqual(self._billed_months(), [JUNE, JULY, AUGUST])

    def _services_only(self, name):
        """Un contrat validé de prestations seules, d'un client neuf."""
        return self._service_contract(name, self._service_owner(name))

    def _dated_service_line(self, contract, catalog, price_unit, **dates):
        """Une ligne de prestation créée avec ses propres dates."""
        return self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": catalog.name,
                "qty_type": "wms_service",
                "wms_service_catalog_id": catalog.id,
                "price_unit": price_unit,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
                # OCA refuse une prochaine date d'avant le début de la ligne.
                "recurring_next_date": dates.get("date_start", self.period_start),
                **dates,
            }
        )

    def test_months_no_line_covers_do_not_hold_back_the_next(self):
        """Contrat de l'année ; Filmage jusqu'en juin, Étiquetage dès novembre :
        juillet à octobre n'ont rien à facturer, et aucune ligne ne les couvre.
        Traités sans facture, ils comptent comme traités : novembre arrive."""
        contract = self._services_only("QA Catch-up gap")
        contract.write(
            {
                "wms_date_start": datetime.date(2026, 1, 1),
                "wms_date_end": datetime.date(2026, 12, 31),
            }
        )
        film = self._catalog("QA_CU_GAP_FILM", "Filmage")
        label = self._catalog("QA_CU_GAP_LABEL", "Étiquetage")
        self._dated_service_line(
            contract, film, 40.0, date_end=datetime.date(2026, 6, 30)
        )
        self._dated_service_line(contract, label, 5.0, date_start=NOVEMBER)
        self._service_event(contract, film, date=datetime.date(2026, 6, 10))
        self._service_event(contract, label, date=datetime.date(2026, 11, 5))

        self._run("2026-07-01")
        self.assertEqual(self._billed_months(contract), [JUNE])
        # Rien du 1er août au 1er décembre. Le 2 décembre : juillet, août,
        # septembre, sans rien à facturer ; une seconde exécution : octobre,
        # puis novembre.
        self._run("2026-12-02")
        self.assertEqual(self._billed_months(contract), [JUNE])
        self._run("2026-12-02")
        self.assertEqual(self._billed_months(contract), [JUNE, NOVEMBER])
        self.assertEqual(
            contract.x_wms_month_end_done_until, datetime.date(2026, 11, 30)
        )

    def test_a_cancelled_line_keeps_the_contract_progress(self):
        """Juin traité sans facture sur sa seule ligne, annulée ensuite et
        remplacée par une ligne de juillet ; le 1er août manqué : le 2
        septembre facture juillet puis août, et les prestations de juillet
        sont sur la facture de juillet, pas en retard sur celle d'août."""
        contract = self._services_only("QA Catch-up cancelled line")
        film = self._catalog("QA_CU_CANCEL_FILM", "Filmage")
        label = self._catalog("QA_CU_CANCEL_LABEL", "Étiquetage")
        film_line = self._service_line(contract, film, 40.0)

        self._run("2026-07-01")
        self.assertFalse(self._billed_months(contract))

        film_line.is_canceled = True
        self._dated_service_line(contract, label, 5.0, date_start=JULY)
        july_event = self._service_event(
            contract, label, date=datetime.date(2026, 7, 10)
        )
        self._service_event(contract, label, date=datetime.date(2026, 8, 12))

        self._run("2026-09-02")

        self.assertEqual(self._billed_months(contract), [JULY, AUGUST])
        self.assertEqual(july_event.invoice_line_id.move_id.x_wms_period_start, JULY)
        self.assertFalse(july_event.invoice_line_id.wms_origin_month)

    def _draft_tariff_contract(self, name):
        """Un client à 21 palettes, son contrat validé dont l'entreposage n'a
        qu'un tarif brouillon, traité jusqu'à fin juin."""
        owner = self._service_owner(name)
        self._wms_pallets(21, owner=owner)
        contract = self._service_contract(name, owner)
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 10.0,
                "rate_storage_late": 5.0,
                "late_rule": "none",
            }
        )
        self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "Storage",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 10.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        with_evidence_write_capability(contract).write(
            {"x_wms_month_end_done_until": datetime.date(2026, 6, 30)}
        )
        return contract, tariff

    def _last_month_end_mail(self):
        return self.env["mail.mail"].search(
            [("model", "=", "res.company"), ("res_id", "=", self.env.company.id)],
            order="id desc",
            limit=1,
        )

    def test_a_month_without_approved_tariff_is_not_processed(self):
        """Juin traité ; juillet a du stock, mais le tarif d'entreposage est
        encore en brouillon le 1er août et le 1er septembre : chaque
        exécution compte une erreur et la notifie, rien n'est facturé,
        juillet n'est pas traité et retient août. Le tarif approuvé (il vaut
        depuis toujours), l'exécution suivante facture juillet, puis août."""
        contract, tariff = self._draft_tariff_contract("QA Catch-up draft tariff")
        june_end = contract.x_wms_month_end_done_until

        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with self.assertLogs(logger, "ERROR") as logs:
            result = self._run("2026-08-01")
        self.assertEqual(result["error_count"], 1)
        self.assertTrue(
            any(contract.name in line and "2026-07-01" in line for line in logs.output),
            logs.output,
        )
        self.assertIn("en échec", self._last_month_end_mail().subject)
        with self.assertLogs(logger, "ERROR"):
            result = self._run("2026-09-01")
        self.assertEqual(result["error_count"], 1)
        self.assertFalse(self._billed_months(contract))
        self.assertEqual(contract.x_wms_month_end_done_until, june_end)

        tariff.action_validate()
        result = self._run("2026-09-01")
        self.assertEqual(result["error_count"], 0)
        self.assertEqual(self._billed_months(contract), [JULY, AUGUST])
        self.assertEqual(
            contract.x_wms_month_end_done_until, datetime.date(2026, 8, 31)
        )

    def test_a_month_without_storage_tariff_is_not_billed_services_only(self):
        """Juillet a du stock au tarif d'entreposage brouillon et une
        prestation confirmée : pas de facture de la seule prestation, qui
        marquerait juillet traité et perdrait son entreposage. Le tarif
        approuvé, la facture de juillet porte l'un et l'autre."""
        contract, tariff = self._draft_tariff_contract("QA Catch-up partial")
        june_end = contract.x_wms_month_end_done_until
        film = self._catalog("QA_CU_PARTIAL_FILM", "Filmage")
        self._service_line(contract, film, 40.0)
        event = self._service_event(contract, film, date=datetime.date(2026, 7, 10))

        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with self.assertLogs(logger, "ERROR"):
            result = self._run("2026-08-01")

        self.assertEqual(result["error_count"], 1)
        self.assertFalse(self._billed_months(contract))
        self.assertFalse(event.invoice_line_id)
        self.assertEqual(contract.x_wms_month_end_done_until, june_end)

        tariff.action_validate()
        result = self._run("2026-08-01")

        self.assertEqual(result["error_count"], 0)
        self.assertEqual(self._billed_months(contract), [JULY])
        july = event.invoice_line_id.move_id
        self.assertEqual(july.x_wms_period_start, JULY)
        self.assertEqual(
            set(july.invoice_line_ids.mapped("wms_billing_code")), {"STO", "SERV"}
        )
        self.assertEqual(
            contract.x_wms_month_end_done_until, datetime.date(2026, 7, 31)
        )

    def test_a_month_processed_without_invoice_is_not_reopened(self):
        """Juillet traité le 1er août sans rien à facturer ; une prestation de
        juillet confirmée ensuite ne rouvre pas juillet à une seconde
        exécution du même jour : elle part en retard sur la facture d'août."""
        contract = self._services_only("QA Catch-up processed month")
        film = self._catalog("QA_CU_DONE_FILM", "Filmage")
        self._service_line(contract, film, 40.0)

        self._run("2026-08-01")
        self.assertFalse(self._billed_months(contract))
        july_event = self._service_event(
            contract, film, date=datetime.date(2026, 7, 20)
        )
        self._run("2026-08-01")
        self.assertFalse(self._billed_months(contract))

        self._run("2026-09-01")
        self.assertEqual(self._billed_months(contract), [AUGUST])
        self.assertEqual(
            july_event.invoice_line_id.move_id.x_wms_period_start, AUGUST
        )

    def test_a_cancelled_draft_of_the_elapsed_month_is_rebuilt(self):
        """Juillet facturé le 1er août, son brouillon annulé avant tout mois
        suivant : une seconde exécution refait juillet, une troisième ne
        refait rien ; septembre facture ensuite août seul."""
        self._run("2026-07-01")
        self._run("2026-08-01")
        july = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        )
        july.button_cancel()

        result = self._run("2026-08-02")
        self.assertEqual((result["created_count"], result["error_count"]), (1, 0))
        self.assertEqual(self._billed_months(), [JUNE, JULY])
        rebuilt = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
                ("state", "!=", "cancel"),
            ]
        )
        self.assertEqual(rebuilt.invoice_line_ids.quantity, 21.0)

        result = self._run("2026-08-02")
        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))
        self._run("2026-09-01")
        self.assertEqual(self._billed_months(), [JUNE, JULY, AUGUST])

    def test_a_malformed_invoice_of_the_elapsed_month_is_still_rejected(self):
        """Juin facturé le 1er juillet, sa facture faussée ensuite : une
        seconde exécution du 1er juillet la contrôle et la refuse."""
        self._run("2026-07-01")
        june = self.env["account.move"].search(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        wrong_partner = self.env["res.partner"].create({"name": "Wrong owner"})
        with_evidence_write_capability(june).write({"partner_id": wrong_partner.id})

        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with self.assertLogs(logger, "ERROR"):
            result = self._run("2026-07-01")

        self.assertEqual((result["created_count"], result["error_count"]), (0, 1))

    def test_notification_names_the_months_caught_up(self):
        self._run("2026-07-01")
        self._run("2026-09-02")

        mail = self.env["mail.mail"].search(
            [("model", "=", "res.company"), ("res_id", "=", self.env.company.id)],
            order="id desc",
            limit=1,
        )
        # Juillet, rattrapé, est nommé ; août est le mois révolu de l'exécution.
        lang = self.env.company.partner_id.lang
        self.assertIn(
            format_date(self.env, JULY, lang_code=lang, date_format="MMMM y"),
            mail.body_html,
        )
        self.assertIn("rattrap", mail.body_html)
