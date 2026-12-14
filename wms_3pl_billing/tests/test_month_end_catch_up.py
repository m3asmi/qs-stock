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
from unittest.mock import patch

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
FORFAIT = 5000.0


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

    def test_the_month_end_mail_names_each_failed_contract_and_its_cause(self):
        """Le lecteur du récapitulatif n'a pas le journal du serveur : le
        contrat en échec, son client, son mois et sa cause y sont nommés."""
        contract, _tariff = self._draft_tariff_contract("QA Catch-up named failure")

        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with self.assertLogs(logger, "ERROR"):
            result = self._run("2026-08-01")

        july = format_date(
            self.env,
            JULY,
            lang_code=self.env.company.partner_id.lang,
            date_format="MMMM y",
        )
        self.assertEqual(
            [(row["contract"], row["client"], row["month"]) for row in result["failures"]],
            [(contract.display_name, contract.partner_id.display_name, july)],
        )
        self.assertIn("no approved tariff", result["failures"][0]["cause"])
        body = self._last_month_end_mail().body_html
        for text in (
            contract.display_name,
            contract.partner_id.display_name,
            july,
            "no approved tariff",
        ):
            self.assertIn(text, body)
        self.assertNotIn("journal du serveur", body)

    def test_a_draft_contract_is_named_among_the_failures(self):
        """Un contrat resté en brouillon, avec du stock et un tarif approuvé,
        n'est pas facturé : la fin de mois le nomme parmi les contrats en
        échec, avec son client, son mois et la validation du DG qui manque
        (fiche D.5 du guide client)."""
        owner = self._service_owner("QA Draft Client Owner")
        self._wms_pallets(21, owner=owner)
        contract = self.env["contract.contract"].create(
            {
                "name": "QA Catch-up draft contract",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 10.0,
                "rate_storage_late": 5.0,
                "late_rule": "none",
            }
        ).action_validate()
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
        self.assertEqual(contract.x_wms_validation_state, "draft")

        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with self.assertLogs(logger, "ERROR"):
            result = self._run("2026-08-01")

        july = format_date(
            self.env,
            JULY,
            lang_code=self.env.company.partner_id.lang,
            date_format="MMMM y",
        )
        rows = [
            row
            for row in result["failures"]
            if row["contract"] == contract.display_name
        ]
        self.assertEqual(
            [(row["client"], row["month"]) for row in rows],
            [(contract.partner_id.display_name, july)],
        )
        self.assertIn("must be validated by the DG", rows[0]["cause"])
        self.assertFalse(self._billed_months(contract))
        body = self._last_month_end_mail().body_html
        # Noms disjoints : la présence du client ne se lit pas dans celle du
        # contrat.
        self.assertNotIn(contract.partner_id.display_name, contract.display_name)
        for text in (
            contract.display_name,
            contract.partner_id.display_name,
            july,
            "must be validated by the DG",
        ):
            self.assertIn(text, body)

    def test_a_technical_failure_keeps_its_detail_in_the_server_log(self):
        """Une exception qui n'est pas une erreur métier nomme son contrat avec
        une cause générique : son détail reste au seul journal du serveur."""
        Contract = type(self.env["contract.contract"])
        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with (
            patch.object(
                Contract,
                "_wms_bill_contract_month",
                side_effect=ValueError("relation qa_internal_detail"),
            ),
            self.assertLogs(logger, "ERROR") as logs,
        ):
            result = self._run("2026-08-01")

        self.assertIn(
            self.contract.display_name, [row["contract"] for row in result["failures"]]
        )
        self.assertEqual(
            {row["cause"] for row in result["failures"]},
            {"Technical error; the server log gives the detail."},
        )
        self.assertTrue(any("qa_internal_detail" in line for line in logs.output))
        body = self._last_month_end_mail().body_html
        self.assertIn(self.contract.display_name, body)
        self.assertNotIn("qa_internal_detail", body)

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

    def test_a_cancelled_draft_is_rebuilt_after_the_calendar_moves_on(self):
        """Juillet facturé le 1er août, son brouillon annulé en août, avant
        tout mois suivant : le 2 septembre refait juillet, puis facture août,
        dans cet ordre."""
        self._run("2026-07-01")
        self._run("2026-08-01")
        self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        ).button_cancel()

        result = self._run("2026-09-02")

        self.assertEqual((result["created_count"], result["error_count"]), (2, 0))
        self.assertEqual(self._billed_months(), [JUNE, JULY, AUGUST])
        self.assertEqual(
            self.contract.x_wms_month_end_done_until, datetime.date(2026, 8, 31)
        )
        result = self._run("2026-09-02")
        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))

    def test_a_cancelled_draft_of_an_older_month_is_rebuilt_once(self):
        """Juillet et août facturés ; le brouillon de juillet, qui attendait
        son approbation, est annulé après la facture d'août : le 1er octobre
        refait juillet, puis facture septembre, dans cet ordre ; une seconde
        exécution ne refait rien."""
        self._run("2026-07-01")
        self._run("2026-08-01")
        self._run("2026-09-01")
        self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        ).button_cancel()

        result = self._run("2026-10-01")

        self.assertEqual((result["created_count"], result["error_count"]), (2, 0))
        self.assertEqual(self._billed_months(), [JUNE, AUGUST, JULY, SEPTEMBER])
        rebuilt = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
                ("state", "!=", "cancel"),
            ]
        )
        self.assertEqual(rebuilt.invoice_line_ids.quantity, 21.0)
        result = self._run("2026-10-01")
        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))
        self.assertEqual(self._billed_months(), [JUNE, AUGUST, JULY, SEPTEMBER])

    def test_a_cancelled_older_month_keeps_the_contract_from_archiving(self):
        """Fini le 31 août et facturé jusque-là, le brouillon de juillet
        annulé : l'archivage attend que la fin de mois refasse juillet."""
        self.contract.write({"wms_date_end": datetime.date(2026, 8, 31)})
        self._run("2026-08-01")
        self._run("2026-09-01")
        self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        ).button_cancel()

        with self.assertRaisesRegex(UserError, "cannot be archived"):
            self.contract.sudo(False).action_archive()
        self.assertTrue(self.contract.active)

        self._run("2026-09-02")
        self.contract.sudo(False).action_archive()
        self.assertFalse(self.contract.active)

    def test_a_cancelled_month_of_late_items_only_is_not_left_pending(self):
        """Prestations seules, fini le 31 août : juin facture sa prestation,
        juillet une seconde prestation de juin saisie en retard. Les deux
        brouillons annulés, le 1er octobre refait juin avec les deux
        prestations ; juillet, qui n'avait rien de son mois, ne reste pas à
        refaire, et le contrat s'archive."""
        contract = self._services_only("QA Cancelled late only")
        contract.wms_date_end = datetime.date(2026, 8, 31)
        film = self._catalog("QA_CANC_LATE_FILM", "Filmage")
        self._service_line(contract, film, 40.0)
        first = self._service_event(contract, film, date=datetime.date(2026, 6, 5))
        self._run("2026-07-01")
        late = self._service_event(contract, film, date=datetime.date(2026, 6, 20))
        self._run("2026-08-01")
        self._run("2026-09-01")
        self.assertEqual(self._billed_months(contract), [JUNE, JULY])
        self.env["account.move"].search(
            [("x_wms_contract_id", "=", contract.id)]
        ).button_cancel()

        self._run("2026-10-01")

        self.assertEqual(self._billed_months(contract), [JUNE])
        june = (first | late).invoice_line_id.move_id
        self.assertEqual(june.x_wms_period_start, JUNE)
        self.assertEqual(len(june), 1)
        self.assertFalse(
            contract._wms_cancelled_processed_months(datetime.date(2026, 8, 31))
        )
        contract.sudo(False).action_archive()
        self.assertFalse(contract.active)

    def test_a_cancelled_older_month_of_late_items_only_is_rebuilt(self):
        """Le même contrat, juillet seul annulé après août : le 2 septembre
        refait juillet avec la prestation de juin arrivée en retard, et le
        contrat s'archive."""
        contract = self._services_only("QA Cancelled late alone")
        contract.wms_date_end = datetime.date(2026, 8, 31)
        film = self._catalog("QA_CANC_ALONE_FILM", "Filmage")
        self._service_line(contract, film, 40.0)
        self._service_event(contract, film, date=datetime.date(2026, 6, 5))
        self._run("2026-07-01")
        late = self._service_event(contract, film, date=datetime.date(2026, 6, 20))
        self._run("2026-08-01")
        self._run("2026-09-01")
        self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        ).button_cancel()

        self._run("2026-09-02")

        self.assertEqual(self._billed_months(contract), [JUNE, JULY])
        self.assertEqual(late.invoice_line_id.move_id.x_wms_period_start, JULY)
        self.assertEqual(late.invoice_line_id.wms_origin_month, JUNE)
        contract.sudo(False).action_archive()
        self.assertFalse(contract.active)

    def test_a_cancelled_month_whose_services_were_rebilled_is_not_pending(self):
        """Prestations seules, fini le 31 août : juin facturé, son brouillon
        annulé, sa prestation refacturée en retard par la facture d'août.
        Juin n'a plus rien à facturer : il n'est pas à refaire, et le
        contrat s'archive."""
        contract = self._services_only("QA Cancelled rebilled")
        contract.wms_date_end = datetime.date(2026, 8, 31)
        film = self._catalog("QA_CANC_REBILL_FILM", "Filmage")
        self._service_line(contract, film, 40.0)
        event = self._service_event(contract, film, date=datetime.date(2026, 6, 5))
        self._run("2026-07-01")
        self._run("2026-08-01")
        self.env["account.move"].search(
            [("x_wms_contract_id", "=", contract.id)]
        ).button_cancel()
        august = self._generate(contract, (AUGUST, datetime.date(2026, 8, 31)))
        self.assertEqual(event.invoice_line_id.move_id, august)

        self.assertFalse(
            contract._wms_cancelled_processed_months(datetime.date(2026, 8, 31))
        )
        contract.sudo(False).action_archive()
        self.assertFalse(contract.active)

    def test_a_cancelled_month_of_an_untracked_late_line_stays_to_redo(self):
        """Une ligne d'un mois d'origine que _wms_has_late_items ne retrouve
        pas (un dépassement reporté ; ici l'entreposage, rattaché à juin) :
        juillet annulé après août reste à refaire."""
        self._run("2026-07-01")
        self._run("2026-08-01")
        self._run("2026-09-01")
        july = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        )
        july.button_cancel()
        # Le mois d'origine est un champ verrouillé de la preuve financière :
        # le test pose directement l'état qu'il veut lire.
        self.env.cr.execute(
            "UPDATE account_move_line SET wms_origin_month = %s WHERE id IN %s",
            (JUNE, tuple(july.invoice_line_ids.ids)),
        )
        july.invoice_line_ids.invalidate_recordset(["wms_origin_month"])
        self.assertEqual(july.invoice_line_ids.mapped("wms_origin_month"), [JUNE])

        self.assertEqual(
            self.contract._wms_cancelled_processed_months(
                datetime.date(2026, 8, 31)
            ),
            [(JULY, datetime.date(2026, 7, 31))],
        )

    def test_a_cancelled_month_stays_pending_until_month_end_redoes_it(self):
        """Juillet annulé après août : il reste à refaire tant que la fin de
        mois ne l'a pas refait ; refait, sa facture annulée le note. La
        facture qui le remplace, annulée à son tour, le laisse à refaire."""
        self._run("2026-07-01")
        self._run("2026-08-01")
        self._run("2026-09-01")
        july = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
            ]
        )
        july.button_cancel()
        july_month = [(JULY, datetime.date(2026, 7, 31))]
        last = datetime.date(2026, 8, 31)
        self.assertFalse(july.x_wms_month_redone)
        self.assertEqual(self.contract._wms_cancelled_processed_months(last), july_month)
        # Personne ne cache un mois à la fin de mois.
        with self.assertRaisesRegex(UserError, "month-end billing records"):
            july.sudo(False).write({"x_wms_month_redone": True})

        # Ni par une valeur par défaut du contexte : aucune facture ne naît
        # refaite.
        with freeze_time("2026-09-02 10:00:00"):
            self.Contract.with_context(
                default_x_wms_month_redone=True
            ).action_wms_billing_month_end()

        self.assertTrue(july.x_wms_month_redone)
        self.assertFalse(self.contract._wms_cancelled_processed_months(last))
        replacement = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", JULY),
                ("state", "!=", "cancel"),
            ]
        )
        self.assertEqual(len(replacement), 1)
        self.assertFalse(replacement.x_wms_month_redone)
        replacement.button_cancel()
        self.assertEqual(self.contract._wms_cancelled_processed_months(last), july_month)

    def test_a_cancelled_month_left_with_nothing_to_bill_is_not_pending(self):
        """A fini le 15 juillet, B dès le 16 facture le forfait de juillet ; la
        facture de juillet de A ne porte qu'un dépassement. Les brouillons de
        juin et de juillet de A annulés, la fin de mois refait juin ; juillet
        n'a plus rien à facturer : il n'est pas repris à l'exécution suivante,
        rien n'est facturé deux fois, et A s'archive."""
        ending, later, _drafts = self._successive_contracts(
            "QA Cancelled nothing left", ("wms_forfait",)
        )
        self._run_without_overflow("2026-07-01")
        line_class = type(self.env["contract.line"])
        with patch.object(line_class, "_wms_forfait_overflow", return_value=3.0):
            self._run("2026-08-01")
        both = ending | later
        cancelled = self.env["account.move"].search(
            [("x_wms_contract_id", "=", ending.id)]
        )
        self.assertEqual(
            sorted(cancelled.mapped("x_wms_period_start")), [JUNE, JULY]
        )
        july_of_a = cancelled.filtered(lambda move: move.x_wms_period_start == JULY)
        self.assertTrue(july_of_a.invoice_line_ids)
        self.assertFalse(
            july_of_a.invoice_line_ids.filtered(
                lambda line: line.wms_forfait_portion == "forfait"
            )
        )
        self.assertEqual(
            self._month_lines(both, JULY, "wms_forfait").move_id.x_wms_contract_id,
            later,
        )
        cancelled.button_cancel()
        july_end = datetime.date(2026, 7, 31)
        self.assertEqual(
            ending._wms_cancelled_processed_months(july_end),
            [(JUNE, datetime.date(2026, 6, 30)), (JULY, july_end)],
        )

        result = self._run_without_overflow("2026-08-02")

        self.assertEqual(result["error_count"], 0)
        self.assertEqual(self._billed_months(ending), [JUNE])
        self.assertFalse(ending._wms_cancelled_processed_months(july_end))
        result = self._run_without_overflow("2026-08-02")
        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))
        self.assertEqual(self._billed_months(ending), [JUNE])
        june_forfait = self._month_lines(both, JUNE, "wms_forfait")
        self.assertEqual(june_forfait.move_id.x_wms_contract_id, ending)
        self.assertEqual(sum(june_forfait.mapped("price_subtotal")), FORFAIT)
        july_forfait = self._month_lines(both, JULY, "wms_forfait")
        self.assertEqual(july_forfait.move_id.x_wms_contract_id, later)
        self.assertEqual(sum(july_forfait.mapped("price_subtotal")), FORFAIT)
        ending.sudo(False).action_archive()
        self.assertFalse(ending.active)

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

    # ── Contrats successifs d'un client ──────────────────────────────────

    def _dated_contract(self, partner, name, kinds, untariffed=(), **dates):
        """Un contrat validé aux bornes ``dates`` ; ``kinds`` dit ses lignes,
        ``untariffed`` celles dont le tarif reste en brouillon (rendus)."""
        contract = self.Contract.create(
            {
                "name": name,
                "partner_id": partner.id,
                "company_id": self.env.company.id,
                "date_start": datetime.date(2025, 1, 1),
                **dates,
            }
        )
        tariffs = {
            "wms_storage": {"tariff_model": "storage", "rate_storage": 10.0},
            "wms_forfait": {
                "tariff_model": "forfait",
                "forfait_amount": FORFAIT,
                "forfait_threshold": 100.0,
                "rate_overflow": 220.0,
            },
        }
        drafts = {}
        for kind in kinds:
            tariff = self.env["wms.tariff.config"].create(
                {"contract_id": contract.id, **tariffs[kind]}
            )
            if kind in untariffed:
                drafts[kind] = tariff
            else:
                tariff.action_validate()
        self.env["contract.line"].create(
            [
                {
                    "contract_id": contract.id,
                    "product_id": self.product.id,
                    "name": kind,
                    "qty_type": kind,
                    "price_unit": 10.0 if kind == "wms_storage" else 1.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": datetime.date(2025, 1, 1),
                }
                for kind in kinds
            ]
        )
        contract.action_wms_validate()
        return contract, drafts

    def _successive_contracts(self, name, kinds, untariffed=()):
        """Un client à trois palettes : A jusqu'au 15 juillet, B dès le 16."""
        partner = self._service_owner(name)
        self._wms_pallets(
            3, owner=partner, received_on=datetime.datetime(2026, 5, 1, 9)
        )
        ending, _drafts = self._dated_contract(
            partner, name + " A", kinds, wms_date_end=datetime.date(2026, 7, 15)
        )
        later, drafts = self._dated_contract(
            partner,
            name + " B",
            kinds,
            untariffed=untariffed,
            wms_date_start=datetime.date(2026, 7, 16),
        )
        return ending, later, drafts

    def _month_lines(self, contracts, month, kind):
        """Les lignes du mois de ``kind`` (forfait : sa part forfait) que
        portent les factures non annulées de ``contracts``."""
        lines = self.env["account.move.line"].search(
            [
                ("move_id.x_wms_contract_id", "in", contracts.ids),
                ("move_id.x_wms_period_start", "=", month),
                ("move_id.state", "!=", "cancel"),
                ("contract_line_id.qty_type", "=", kind),
                ("wms_origin_month", "=", False),
            ]
        )
        if kind == "wms_forfait":
            lines = lines.filtered(lambda line: line.wms_forfait_portion == "forfait")
        return lines

    def _run_without_overflow(self, day):
        line_class = type(self.env["contract.line"])
        with patch.object(line_class, "_wms_forfait_overflow", return_value=0.0):
            return self._run(day)

    def test_successor_never_processed_leaves_the_missed_month_to_the_ending_contract(
        self,
    ):
        """A traité jusqu'à fin juin, fini le 15 juillet ; B validé dès le 16,
        jamais traité ; le 1er août manqué. Le 2 septembre, B ne commence
        qu'en août (jamais traité, il ne remonte pas) : A ne lui cède donc pas
        juillet et le facture en entier, puis B facture août. Rien de perdu,
        rien deux fois, rien à une seconde exécution."""
        ending, later, _drafts = self._successive_contracts(
            "QA Catch-up successor", ("wms_storage",)
        )
        self._run("2026-07-01")
        self.assertEqual(
            ending.x_wms_month_end_done_until, datetime.date(2026, 6, 30)
        )

        self._run("2026-09-02")

        both = ending | later
        july = self._month_lines(both, JULY, "wms_storage")
        self.assertEqual(july.move_id.x_wms_contract_id, ending)
        self.assertEqual(sum(july.mapped("quantity")), 3.0)
        self.assertEqual(self._billed_months(later), [AUGUST])
        august = self._month_lines(both, AUGUST, "wms_storage")
        self.assertEqual(august.move_id.x_wms_contract_id, later)
        self.assertEqual(sum(august.mapped("quantity")), 3.0)
        self.assertEqual(
            later.x_wms_month_end_done_until, datetime.date(2026, 8, 31)
        )

        result = self._run("2026-09-02")
        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))

    def test_successor_of_a_contract_never_processed_bills_the_elapsed_month(self):
        """A et B jamais traités (repris d'un autre système) : le 2 septembre,
        B ne facture qu'août, comme tout contrat jamais traité."""
        _ending, later, _drafts = self._successive_contracts(
            "QA Catch-up takeover", ("wms_storage",)
        )

        self._run("2026-09-02")

        self.assertEqual(self._billed_months(later), [AUGUST])

    def test_successor_refused_by_month_end_does_not_receive_the_forfait(self):
        """B a un tarif de forfait approuvé, son entreposage en brouillon : la
        fin de mois refuserait son mois, A ne lui cède donc rien et facture
        juillet en entier. Le tarif de B approuvé, B ne refacture rien de
        juillet, puis facture août."""
        ending, later, drafts = self._successive_contracts(
            "QA Catch-up refused successor",
            ("wms_storage", "wms_forfait"),
            untariffed=("wms_storage",),
        )
        self._run_without_overflow("2026-07-01")

        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with self.assertLogs(logger, "ERROR") as logs:
            result = self._run_without_overflow("2026-08-01")
        self.assertEqual(result["error_count"], 1)
        self.assertTrue(
            any(later.name in line and "2026-07-01" in line for line in logs.output),
            logs.output,
        )

        both = ending | later
        storage = self._month_lines(both, JULY, "wms_storage")
        forfait = self._month_lines(both, JULY, "wms_forfait")
        self.assertEqual(storage.move_id.x_wms_contract_id, ending)
        self.assertEqual(sum(storage.mapped("quantity")), 3.0)
        self.assertEqual(forfait.move_id.x_wms_contract_id, ending)
        self.assertEqual(sum(forfait.mapped("price_subtotal")), FORFAIT)
        self.assertFalse(self._billed_months(later))

        drafts["wms_storage"].action_validate()
        result = self._run_without_overflow("2026-09-01")

        self.assertEqual(result["error_count"], 0)
        self.assertEqual(self._month_lines(both, JULY, "wms_storage"), storage)
        self.assertEqual(self._month_lines(both, JULY, "wms_forfait"), forfait)
        august_storage = self._month_lines(both, AUGUST, "wms_storage")
        self.assertEqual(august_storage.move_id.x_wms_contract_id, later)
        august_forfait = self._month_lines(both, AUGUST, "wms_forfait")
        self.assertEqual(sum(august_forfait.mapped("price_subtotal")), FORFAIT)
        self.assertEqual(
            later.x_wms_month_end_done_until, datetime.date(2026, 8, 31)
        )

    def test_cancelled_older_month_of_successive_contracts_stays_with_the_successor(
        self,
    ):
        """A fini le 15 juillet avec une prestation de juillet, B dès le 16 :
        B facture l'entreposage de juillet en entier. Août facturé, les deux
        brouillons de juillet annulés : la fin de mois du 1er octobre sait que
        B refait juillet, et A ne le lui reprend pas."""
        ending, later, _drafts = self._successive_contracts(
            "QA Cancelled successive", ("wms_storage",)
        )
        film = self._catalog("QA_CANC_SUCC_FILM", "Filmage")
        self._dated_service_line(ending, film, 40.0)
        self._service_event(ending, film, date=datetime.date(2026, 7, 10))
        self._run("2026-07-01")
        self._run("2026-08-01")
        self._run("2026-09-01")
        both = ending | later
        july_storage = self._month_lines(both, JULY, "wms_storage")
        self.assertEqual(july_storage.move_id.x_wms_contract_id, later)
        self.env["account.move"].search(
            [
                ("x_wms_contract_id", "in", both.ids),
                ("x_wms_period_start", "=", JULY),
            ]
        ).button_cancel()

        july_end = datetime.date(2026, 7, 31)
        self.assertTrue(
            later.with_context(
                wms_month_end_run_month=SEPTEMBER
            )._wms_month_end_will_process(JULY, july_end)
        )
        self._run("2026-10-01")

        storage = self._month_lines(both, JULY, "wms_storage")
        self.assertEqual(storage.move_id.x_wms_contract_id, later)
        self.assertEqual(sum(storage.mapped("quantity")), 3.0)
        self.assertEqual(
            self._month_lines(both, JULY, "wms_service").move_id.x_wms_contract_id,
            ending,
        )

    # ── Contrats successifs archivés ──────────────────────────────────────
    # Un contrat dont la fin de mois n'a pas facturé tous les mois ne
    # s'archive que par le superutilisateur (reprise de données) : ces cas
    # disent ce que la fin de mois fait alors.

    def test_ending_contract_archived_leaves_its_last_month_to_the_successor(self):
        """A, fini le 15 juillet, archivé avant la fin de mois : B facture
        juillet en entier. A réactivé, puis B archivé : A rattrape juillet
        sans le refacturer (la facture de B archivé compte)."""
        ending, later, _drafts = self._successive_contracts(
            "QA Archived ending", ("wms_storage", "wms_forfait")
        )
        self._run_without_overflow("2026-07-01")
        ending.sudo().action_archive()

        self._run_without_overflow("2026-08-01")

        both = ending | later
        storage = self._month_lines(both, JULY, "wms_storage")
        forfait = self._month_lines(both, JULY, "wms_forfait")
        self.assertEqual(storage.move_id.x_wms_contract_id, later)
        self.assertEqual(sum(storage.mapped("quantity")), 3.0)
        self.assertEqual(forfait.move_id.x_wms_contract_id, later)
        self.assertEqual(sum(forfait.mapped("price_subtotal")), FORFAIT)

        later.sudo().action_archive()
        ending.action_unarchive()
        self._run_without_overflow("2026-09-01")

        self.assertEqual(self._month_lines(both, JULY, "wms_storage"), storage)
        self.assertEqual(self._month_lines(both, JULY, "wms_forfait"), forfait)
        # Juillet traité par A, sans rien facturer deux fois ; août, qu'il ne
        # couvre pas, ne l'est pas.
        self.assertEqual(
            ending.x_wms_month_end_done_until, datetime.date(2026, 7, 31)
        )

    def test_successor_archived_leaves_the_month_to_the_ending_contract(self):
        """B archivé avant la fin de mois : A facture juillet en entier. B
        réactivé ne remonte pas à juillet (jamais traité) et facture août."""
        ending, later, _drafts = self._successive_contracts(
            "QA Archived successor", ("wms_storage", "wms_forfait")
        )
        self._run_without_overflow("2026-07-01")
        later.sudo().action_archive()

        self._run_without_overflow("2026-08-01")

        both = ending | later
        storage = self._month_lines(both, JULY, "wms_storage")
        forfait = self._month_lines(both, JULY, "wms_forfait")
        self.assertEqual(storage.move_id.x_wms_contract_id, ending)
        self.assertEqual(sum(storage.mapped("quantity")), 3.0)
        self.assertEqual(forfait.move_id.x_wms_contract_id, ending)
        self.assertEqual(sum(forfait.mapped("price_subtotal")), FORFAIT)

        later.action_unarchive()
        self._run_without_overflow("2026-09-01")

        self.assertEqual(self._month_lines(both, JULY, "wms_storage"), storage)
        self.assertEqual(self._month_lines(both, JULY, "wms_forfait"), forfait)
        self.assertEqual(self._billed_months(later), [AUGUST])

    def test_archived_ending_contract_bills_its_missed_month_once_reactivated(self):
        """A archivé avec juillet non traité, B jamais traité, le 1er août
        manqué : le 2 septembre, personne ne facture juillet (un contrat
        archivé n'est pas facturé, B ne remonte pas). A réactivé, la fin de
        mois suivante le lui fait facturer en entier, une fois."""
        ending, later, _drafts = self._successive_contracts(
            "QA Archived missed", ("wms_storage",)
        )
        self._run("2026-07-01")
        ending.sudo().action_archive()

        self._run("2026-09-02")

        both = ending | later
        self.assertFalse(self._month_lines(both, JULY, "wms_storage"))
        self.assertEqual(self._billed_months(later), [AUGUST])

        ending.action_unarchive()
        self._run("2026-09-03")

        july = self._month_lines(both, JULY, "wms_storage")
        self.assertEqual(july.move_id.x_wms_contract_id, ending)
        self.assertEqual(sum(july.mapped("quantity")), 3.0)
        self.assertEqual(self._billed_months(later), [AUGUST])

    # ── Archivage d'un contrat de facturation ─────────────────────────────

    def test_contract_with_unbilled_months_cannot_be_archived(self):
        """A, fini le 15 juillet, traité jusqu'à fin juin : ni l'archivage ni
        l'écriture de ``active`` ne passent, juillet ne serait facturé par
        personne. La fin de mois du 1er août l'a facturé : A s'archive."""
        ending, _later, _drafts = self._successive_contracts(
            "QA Archive guard", ("wms_storage",)
        )
        self._run("2026-07-01")
        with self.assertRaisesRegex(UserError, "cannot be archived"):
            ending.sudo(False).action_archive()
        with self.assertRaisesRegex(UserError, "cannot be archived"):
            ending.sudo(False).write({"active": False})
        self.assertTrue(ending.active)

        self._run("2026-08-01")
        ending.sudo(False).action_archive()
        self.assertFalse(ending.active)

    def test_contract_without_end_date_cannot_be_archived(self):
        """Sans date de fin, la fin de mois a toujours un mois à facturer."""
        self._run("2026-07-01")
        with self.assertRaisesRegex(UserError, "end date"):
            self.contract.sudo(False).action_archive()

    def test_archive_is_checked_on_the_dates_written_with_it(self):
        """Fini le 31 juillet et facturé jusque-là, le contrat s'archiverait ;
        reculer sa fin au 31 août dans la même écriture laisse août à
        facturer : refusé."""
        self.contract.write({"wms_date_end": datetime.date(2026, 7, 31)})
        self._run("2026-08-01")
        with self.assertRaisesRegex(UserError, "cannot be archived"):
            self.contract.sudo(False).write(
                {"active": False, "wms_date_end": datetime.date(2026, 8, 31)}
            )
        self.assertTrue(self.contract.active)
        self.assertEqual(self.contract.wms_date_end, datetime.date(2026, 7, 31))

        self.contract.sudo(False).action_archive()
        self.assertFalse(self.contract.active)

    def test_contract_month_end_will_never_bill_can_be_archived(self):
        """Rien à facturer : un contrat en brouillon, un contrat qui n'a
        encore couvert aucun jour, un contrat jamais traité fini avant le
        mois révolu (la fin de mois ne remonte pas avant lui). Un contrat
        jamais traité dont le mois de fin reste à facturer est refusé."""
        def contract(name, **dates):
            # Un client par contrat : un seul contrat de facturation par
            # client et par période.
            name = "QA Archive " + name
            return self._dated_contract(
                self._service_owner(name), name, ("wms_storage",), **dates
            )[0]

        draft = contract("draft")
        with_evidence_write_capability(draft).write(
            {"x_wms_validation_state": "draft"}
        )
        future = contract("future", wms_date_start=datetime.date(2026, 9, 1))
        old = contract(
            "old",
            wms_date_start=datetime.date(2026, 1, 1),
            wms_date_end=datetime.date(2026, 3, 31),
        )
        recent = contract(
            "recent",
            wms_date_start=datetime.date(2026, 4, 1),
            wms_date_end=datetime.date(2026, 7, 15),
        )
        with freeze_time("2026-07-20 10:00:00"):
            (draft | future | old).sudo(False).action_archive()
            with self.assertRaisesRegex(UserError, "cannot be archived"):
                recent.sudo(False).action_archive()
        self.assertFalse((draft | future | old).filtered("active"))
        self.assertTrue(recent.active)

    def test_contract_with_a_late_item_cannot_be_archived(self):
        """Fini le 15 juillet, juillet traité sans rien à facturer ; une
        prestation de juillet confirmée ensuite attend la fin de mois
        suivante : l'archivage est refusé jusqu'à ce qu'elle la facture."""
        contract = self._services_only("QA Archive late item")
        contract.wms_date_end = datetime.date(2026, 7, 15)
        film = self._catalog("QA_ARCH_LATE_FILM", "Filmage")
        self._service_line(contract, film, 40.0)
        self._run("2026-08-01")
        event = self._service_event(contract, film, date=datetime.date(2026, 7, 10))

        with self.assertRaisesRegex(UserError, "cannot be archived"):
            contract.sudo(False).action_archive()

        self._run("2026-09-01")
        self.assertEqual(event.invoice_line_id.wms_origin_month, JULY)
        contract.sudo(False).action_archive()
        self.assertFalse(contract.active)

    # ── Premier mois en échec ──────────────────────────────────────────────

    def _run_failing_for(self, contract, day):
        """La fin de mois du ``day``, la facture de ``contract`` en échec."""
        model_class = type(self.Contract)
        generate = model_class._generate_invoice_draft

        def fail_for_contract(model, billed, period_start, period_end):
            if billed == contract:
                raise UserError("QA month-end failure")
            return generate(model, billed, period_start, period_end)

        logger = "odoo.addons.wms_3pl_billing.models.contract_contract"
        with (
            patch.object(model_class, "_generate_invoice_draft", fail_for_contract),
            self.assertLogs(logger, "ERROR"),
        ):
            return self._run_without_overflow(day)

    def test_first_month_failure_is_caught_up_next_run(self):
        """Jamais traité, son premier mois (juillet) échoue le 1er août : le
        2 septembre facture juillet, puis août ; une seconde exécution rien."""
        result = self._run_failing_for(self.contract, "2026-08-01")
        self.assertEqual(result["error_count"], 1)
        self.assertFalse(self._billed_months())

        result = self._run("2026-09-02")

        self.assertEqual((result["created_count"], result["error_count"]), (2, 0))
        self.assertEqual(self._billed_months(), [JULY, AUGUST])
        result = self._run("2026-09-02")
        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))

    def test_successor_first_month_failure_is_caught_up_next_run(self):
        """A traité jusqu'à fin juin, fini le 15 juillet ; B dès le 16, jamais
        traité. Le 1er août, A cède juillet à B, dont le mois échoue. Le 2
        septembre, B facture juillet en entier, une fois, puis août ; une
        seconde exécution ne crée rien."""
        ending, later, _drafts = self._successive_contracts(
            "QA First month fails", ("wms_storage", "wms_forfait")
        )
        self._run_without_overflow("2026-07-01")

        result = self._run_failing_for(later, "2026-08-01")

        self.assertEqual(result["error_count"], 1)
        both = ending | later
        self.assertFalse(self._month_lines(both, JULY, "wms_storage"))
        self.assertFalse(self._month_lines(both, JULY, "wms_forfait"))
        self.assertEqual(
            ending.x_wms_month_end_done_until, datetime.date(2026, 7, 31)
        )

        result = self._run_without_overflow("2026-09-02")

        self.assertEqual(result["error_count"], 0)
        storage = self._month_lines(both, JULY, "wms_storage")
        forfait = self._month_lines(both, JULY, "wms_forfait")
        self.assertEqual(storage.move_id.x_wms_contract_id, later)
        self.assertEqual(sum(storage.mapped("quantity")), 3.0)
        self.assertEqual(forfait.move_id.x_wms_contract_id, later)
        self.assertEqual(sum(forfait.mapped("price_subtotal")), FORFAIT)
        self.assertEqual(self._billed_months(later), [JULY, AUGUST])

        result = self._run_without_overflow("2026-09-02")
        self.assertEqual((result["created_count"], result["error_count"]), (0, 0))
        self.assertEqual(self._month_lines(both, JULY, "wms_storage"), storage)
        self.assertEqual(self._month_lines(both, JULY, "wms_forfait"), forfait)
