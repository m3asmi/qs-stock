# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Ce qui arrive après la facture d'un mois se facture sur la suivante
(décision de Rachid du 11 octobre 2026).

Une prestation confirmée ou une couverture du risque datée d'un mois déjà
facturé n'était plus jamais facturée : la facture du mois suivant ne lisait
que son propre mois. Elle facture désormais, une fois, tout ce qui reste
non facturé depuis le début du contrat, sur une ligne par mois d'origine qui
porte ce mois dans son libellé et dans un champ.
"""
import datetime

from freezegun import freeze_time

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common_received_pallets import create_received_pallets
from .test_service_accessoire import ServiceAccessoireMixin

AUG = (datetime.date(2026, 8, 1), datetime.date(2026, 8, 31))
SEP = (datetime.date(2026, 9, 1), datetime.date(2026, 9, 30))
OCT = (datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))
NOV = (datetime.date(2026, 11, 1), datetime.date(2026, 11, 30))


class LateEntriesCase(ServiceAccessoireMixin):
    def _late_contract(self, name, start=SEP[0]):
        contract = self._service_contract(name, self._service_owner(name))
        contract.wms_date_start = start
        return contract

    @staticmethod
    def _current(move):
        return move.invoice_line_ids.filtered(lambda line: not line.wms_origin_month)

    @staticmethod
    def _late(move, month):
        return move.invoice_line_ids.filtered(
            lambda line: line.wms_origin_month == month
        )


@tagged("post_install", "-at_install")
class TestLateServiceEvents(LateEntriesCase):
    def setUp(self):
        super().setUp()
        self.contract = self._late_contract("QA Late Services")
        self.film = self._catalog("QA_LATE_FILM", "Filmage")
        self.film_line = self._service_line(self.contract, self.film, 40.0)

    def test_service_confirmed_after_its_invoice_goes_on_the_next_one(self):
        on_time = self._service_event(
            self.contract, self.film, date=datetime.date(2026, 9, 5)
        )
        late = self._service_event(
            self.contract,
            self.film,
            date=datetime.date(2026, 9, 20),
            quantity=2.0,
            state="proposed",
        )
        before_start = self._service_event(
            self.contract, self.film, date=datetime.date(2026, 8, 20), quantity=5.0
        )
        september = self._generate(self.contract, SEP)
        self.assertEqual(on_time.invoice_line_id, september.invoice_line_ids)
        self.assertAlmostEqual(september.amount_untaxed, 40.0, places=2)

        # Confirmée le 3 octobre, après la facture de septembre.
        late.action_confirm()
        october_event = self._service_event(
            self.contract, self.film, date=datetime.date(2026, 10, 3)
        )
        october = self._generate(self.contract, OCT)

        current = self._current(october)
        self.assertEqual(current.quantity, 1.0)
        self.assertEqual(october_event.invoice_line_id, current)
        late_line = self._late(october, SEP[0])
        self.assertEqual(len(late_line), 1)
        self.assertEqual(late_line.contract_line_id, self.film_line)
        self.assertEqual(late_line.quantity, 2.0)
        self.assertEqual(late_line.price_unit, 40.0)
        self.assertIn("Filmage", late_line.name)
        self.assertIn("September 2026", late_line.name)
        self.assertEqual(late_line.wms_billing_code, "SERV")
        self.assertEqual(late.invoice_line_id, late_line)
        self.assertEqual(len(october.invoice_line_ids), 2)
        self.assertAlmostEqual(october.amount_untaxed, 120.0, places=2)

        # Jamais deux fois ; jamais avant le début du contrat.
        self.assertFalse(self._generate(self.contract, NOV))
        self.assertFalse(before_start.invoice_line_id)

    def test_each_month_of_origin_has_its_own_line(self):
        self.contract.wms_date_start = AUG[0]
        self._service_event(self.contract, self.film, date=datetime.date(2026, 8, 12))
        self._service_event(
            self.contract, self.film, date=datetime.date(2026, 9, 12), quantity=3.0
        )
        october = self._generate(self.contract, OCT)
        self.assertEqual(self._late(october, AUG[0]).quantity, 1.0)
        self.assertEqual(self._late(october, SEP[0]).quantity, 3.0)
        self.assertFalse(self._current(october))

    def test_an_invoiced_service_is_locked(self):
        billed = self._service_event(
            self.contract, self.film, date=datetime.date(2026, 9, 5)
        )
        self._generate(self.contract, SEP)
        free = self._service_event(
            self.contract, self.film, date=datetime.date(2026, 9, 6)
        )

        with self.assertRaises(UserError):
            billed.write({"quantity": 3.0})
        with self.assertRaises(UserError):
            billed.action_discard()
        with self.assertRaises(UserError):
            billed.unlink()
        self.assertEqual(billed.quantity, 1.0)
        self.assertEqual(billed.state, "confirmed")

        # Ni rattacher ni détacher à la main : seule la facturation le fait.
        with self.assertRaises(UserError):
            free.write({"invoice_line_id": billed.invoice_line_id.id})
        with self.assertRaises(UserError):
            self._service_event(
                self.contract,
                self.film,
                date=datetime.date(2026, 9, 7),
                invoice_line_id=billed.invoice_line_id.id,
            )
        free.write({"quantity": 4.0})
        self.assertEqual(free.quantity, 4.0)

    def test_late_service_of_an_ended_contract_is_billed_at_month_end(self):
        """Contrat terminé le 30 septembre : la prestation du 20 septembre,
        confirmée en octobre, part sur une facture d'octobre qui ne porte
        qu'elle."""
        self.contract.wms_date_end = SEP[1]
        self._service_event(self.contract, self.film, date=datetime.date(2026, 9, 5))
        self._generate(self.contract, SEP)
        late = self._service_event(
            self.contract,
            self.film,
            date=datetime.date(2026, 9, 20),
            quantity=2.0,
            state="proposed",
        )
        late.action_confirm()
        with freeze_time("2026-11-03 08:00:00"):
            self.env["contract.contract"].action_wms_billing_month_end()
        october = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", OCT[0]),
                ("state", "!=", "cancel"),
            ]
        )
        self.assertEqual(len(october.invoice_line_ids), 1)
        self.assertEqual(october.invoice_line_ids.wms_origin_month, SEP[0])
        self.assertEqual(late.invoice_line_id, october.invoice_line_ids)

    def test_a_billed_line_cannot_be_deleted_while_its_invoice_stands(self):
        event = self._service_event(
            self.contract, self.film, date=datetime.date(2026, 9, 5)
        )
        september = self._generate(self.contract, SEP)
        with self.assertRaises(UserError):
            september.invoice_line_ids.unlink()
        with self.assertRaises(UserError):
            september.unlink()
        self.assertEqual(event.invoice_line_id, september.invoice_line_ids)

    def test_a_cancelled_invoice_billed_again_cannot_come_back(self):
        """Annulée, la facture de septembre rend ses prestations, que la
        facture d'octobre reprend ; elle ne revient jamais en brouillon, même
        avant cette refacturation : la correction passe par la fin de mois."""
        self._service_event(self.contract, self.film, date=datetime.date(2026, 9, 5))
        september = self._generate(self.contract, SEP)
        september.button_cancel()
        with self.assertRaisesRegex(UserError, "cannot come back"):
            september.button_draft()
        self.assertEqual(september.state, "cancel")

        october = self._generate(self.contract, OCT)
        self.assertTrue(self._late(october, SEP[0]))
        with self.assertRaises(UserError):
            september.button_draft()
        self.assertEqual(september.state, "cancel")

    def test_a_state_write_cannot_bring_back_a_rebilled_invoice(self):
        self._service_event(self.contract, self.film, date=datetime.date(2026, 9, 5))
        september = self._generate(self.contract, SEP)
        september.button_cancel()
        self._generate(self.contract, OCT)
        with self.assertRaises(UserError):
            september.write({"state": "draft"})
        self.assertEqual(september.state, "cancel")

    def _oca_service_due_in_october(self):
        """Une ligne post-payée qu'OCA tient pour due en octobre, et sa
        prestation de septembre."""
        catalog = self._catalog("QA_LATE_OCA", "Étiquetage")
        self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.product.id,
                "name": "Étiquetage",
                "qty_type": "wms_service",
                "wms_service_catalog_id": catalog.id,
                "price_unit": 5.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "recurring_invoicing_type": "post-paid",
                "date_start": SEP[0],
                "recurring_next_date": OCT[0],
            }
        )
        self.film_line.is_canceled = True
        event = self._service_event(
            self.contract, catalog, date=datetime.date(2026, 9, 5), quantity=3.0
        )
        self.assertEqual(self.contract.recurring_next_date, OCT[0])
        return event

    def _oca_september_invoice(self):
        """Septembre facturé par OCA avant que son bouton ne refuse un contrat
        3PL : une facture qui ne porte aucune identité de période 3PL."""
        event = self._oca_service_due_in_october()
        moves = self.env["account.move"].create(
            self.contract._prepare_recurring_invoices_values()
        )
        self.assertFalse(moves.x_wms_period_start)
        self.assertEqual(moves.invoice_line_ids.quantity, 3.0)
        return event, moves

    def test_oca_create_invoices_refuses_the_services_of_a_3pl_contract(self):
        """Le bouton « Créer les factures » d'OCA refuse le contrat : ses
        prestations de septembre restent à la fin de mois de septembre."""
        event = self._oca_service_due_in_october()
        with self.assertRaisesRegex(UserError, "month-end billing"):
            self.contract.recurring_create_invoice()
        self.assertFalse(event.invoice_line_id)
        self.assertEqual(self.contract.recurring_next_date, OCT[0])
        september = self._generate(self.contract, SEP)
        self.assertEqual(event.invoice_line_id.move_id, september)

    def test_history_of_oca_invoices_is_linked_at_upgrade(self):
        """Une facture OCA d'avant le lien : la mise à jour retrouve sa
        période par le calcul d'OCA et rattache ses prestations."""
        event, moves = self._oca_september_invoice()
        self.env.flush_all()
        self.env.cr.execute("UPDATE wms_service_event SET invoice_line_id = NULL")
        self.env.invalidate_all()

        linked = self.env["wms.service.event"]._wms_link_invoiced_history()
        self.assertEqual(linked, event)
        self.assertEqual(event.invoice_line_id, moves.invoice_line_ids)
        self.assertFalse(self._generate(self.contract, OCT))

    def _billing_users(self):
        """Comptable, Resp. Admin et DG : tous administrateurs comptables."""
        return tuple(
            new_test_user(
                self.env,
                login="old_oca_%s" % name,
                groups="base.group_user,account.group_account_manager" + extra,
                company_id=self.env.company.id,
            )
            for name, extra in (
                ("accountant", ""),
                ("finance", ",wms_security.group_finance"),
                ("dg", ",wms_3pl_billing.group_dg"),
            )
        )

    def test_an_old_oca_invoice_is_posted_only_through_the_approval(self):
        """Une facture OCA d'avant le refus n'a pas d'identité 3PL : elle passe
        quand même par la vérification du Resp. Admin et la confirmation DG."""
        _event, move = self._oca_september_invoice()
        accountant, finance, dg = self._billing_users()
        line = move.invoice_line_ids.with_user(accountant)
        with self.assertRaisesRegex(UserError, "approval"):
            line.write({"contract_line_id": False})
        self.assertTrue(move.invoice_line_ids.contract_line_id)
        # Seule l'action de régularisation pose le lien d'origine.
        with self.assertRaisesRegex(UserError, "regularisation"):
            line.write({"wms_regularisation_origin_id": line.id})
        self.assertFalse(move.invoice_line_ids.wms_regularisation_origin_id)
        self.assertTrue(move.x_wms_needs_approval, "the approval buttons show")
        for post in (
            lambda m: m.action_post(),
            lambda m: m._post(soft=False),
            lambda m: m.write({"state": "posted"}),
        ):
            with self.assertRaisesRegex(UserError, "cannot be posted"):
                post(move.with_user(accountant))
        self.assertEqual(move.state, "draft")

        move.with_user(finance).action_wms_invoice_validate()
        move.with_user(dg).action_wms_invoice_confirm()
        self.assertEqual((move.state, move.x_wms_validation_state), ("posted", "invoiced"))

    def _assert_gated(self, move, accountant):
        self.assertTrue(move.x_wms_needs_approval)
        with self.assertRaisesRegex(UserError, "cannot be posted"):
            move.with_user(accountant).action_post()
        self.assertEqual(move.state, "draft")

    def test_an_old_oca_invoice_stays_gated_once_retyped_by_hand(self):
        """Sa ligne 3PL supprimée et ressaisie à la main, la facture attend
        toujours l'approbation ; la facture brouillon entière se supprime
        comme avant."""
        _event, move = self._oca_september_invoice()
        accountant = self._billing_users()[0]
        move.invoice_line_ids.with_user(accountant).unlink()
        self.env["account.move.line"].with_user(accountant).create(
            {"move_id": move.id, "name": "Typed by hand", "quantity": 3.0, "price_unit": 5.0}
        )
        self.assertFalse(move.invoice_line_ids.contract_line_id)
        self._assert_gated(move, accountant)

        move.with_user(accountant).unlink()
        self.assertFalse(move.exists())

    def test_an_old_oca_invoice_stays_gated_when_its_contract_line_changes_type(self):
        _event, move = self._oca_september_invoice()
        accountant = self._billing_users()[0]
        move.invoice_line_ids.contract_line_id.write(
            {"qty_type": "fixed", "wms_service_catalog_id": False}
        )
        self._assert_gated(move, accountant)
        with self.assertRaisesRegex(UserError, "cannot be lifted"):
            move.with_user(accountant).write({"x_wms_needs_approval": False})
        self.assertTrue(move.x_wms_needs_approval)

    def test_a_regularisation_origin_is_never_forged_on_a_line(self):
        _event, move = self._oca_september_invoice()
        accountant = self._billing_users()[0]
        line = move.invoice_line_ids
        Line = self.env["account.move.line"].with_user(accountant)
        vals = {"move_id": move.id, "name": "Forged", "quantity": 1.0, "price_unit": 1.0}
        with self.assertRaisesRegex(UserError, "regularisation action only"):
            Line.create(dict(vals, wms_regularisation_origin_id=line.id))
        with self.assertRaisesRegex(UserError, "regularisation action only"):
            Line.with_context(default_wms_regularisation_origin_id=line.id).create(vals)
        self.assertEqual(move.invoice_line_ids, line)

    def test_a_cancelled_old_oca_invoice_keeps_its_contract_line_link(self):
        """Annulée, la facture garde son lien : remise en brouillon, elle
        attend toujours l'approbation."""
        _event, move = self._oca_september_invoice()
        accountant = self._billing_users()[0]
        move.with_user(accountant).button_cancel()
        self.assertEqual(move.state, "cancel")
        with self.assertRaisesRegex(UserError, "approval"):
            move.invoice_line_ids.with_user(accountant).write({"contract_line_id": False})
        self.assertTrue(move.invoice_line_ids.contract_line_id)

    def test_a_billed_line_cannot_be_edited_while_its_invoice_stands(self):
        self._service_event(self.contract, self.film, date=datetime.date(2026, 9, 5))
        line = self._generate(self.contract, SEP).invoice_line_ids
        for vals in ({"quantity": 0.0}, {"price_unit": 0.0}):
            with self.subTest(vals=vals), self.assertRaises(UserError):
                line.write(vals)
        self.assertEqual(line.quantity, 1.0)
        self.assertEqual(line.price_unit, 40.0)

    def test_a_context_default_cannot_link_a_service(self):
        self._service_event(self.contract, self.film, date=datetime.date(2026, 9, 5))
        line = self._generate(self.contract, SEP).invoice_line_ids
        with self.assertRaises(UserError):
            self.env["wms.service.event"].with_context(
                default_invoice_line_id=line.id
            ).create(
                {
                    "catalog_id": self.film.id,
                    "contract_id": self.contract.id,
                    "date": datetime.date(2026, 9, 8),
                }
            )

    def test_a_cancelled_invoice_releases_its_services(self):
        event = self._service_event(
            self.contract, self.film, date=datetime.date(2026, 9, 5)
        )
        september = self._generate(self.contract, SEP)
        september.button_cancel()

        event.write({"quantity": 2.0})
        regenerated = self._generate(self.contract, SEP)
        self.assertEqual(event.invoice_line_id, regenerated.invoice_line_ids)
        self.assertEqual(regenerated.invoice_line_ids.quantity, 2.0)


@tagged("post_install", "-at_install")
class TestLateRiskCoverage(LateEntriesCase):
    def setUp(self):
        super().setUp()
        self.contract = self._late_contract("QA Late Risk")
        self.contract.wms_risk_coverage_rate = 1.0
        with freeze_time("2026-08-10 12:00:00"):
            self.tariff = self.env["wms.tariff.config"].create(
                {
                    "contract_id": self.contract.id,
                    "tariff_model": "insurance",
                    "rate_insurance": 1.0,
                }
            )
            self.tariff.action_validate()
        self.risk_line = self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.product.id,
                "name": "Couverture du risque",
                "qty_type": "wms_insurance",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )

    def _received(self, when):
        return create_received_pallets(
            self.env["wms.pallet"],
            [
                {
                    "owner_id": self.contract.partner_id.id,
                    "product_id": self.product.id,
                    "carton_qty": 1,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "declared_value": 1000.0,
                    "reception_datetime": when,
                    "company_id": self.env.company.id,
                }
            ],
        )

    def test_unbilled_september_pallet_is_billed_in_october_at_the_contract_rate(self):
        on_time = self._received(datetime.datetime(2026, 9, 2, 9, 0))
        september = self._generate(self.contract, SEP)
        self.assertAlmostEqual(september.amount_untaxed, 10.0, places=2)
        self.assertTrue(on_time.risk_coverage_invoiced)

        # Une version de grille à 2 % à partir d'octobre n'est que l'historique :
        # le taux facturé reste celui du contrat, 1 % (décision du 17 octobre 2026).
        version = self.env["wms.tariff.config"].browse(
            self.tariff.action_new_version()["res_id"]
        )
        version.write({"rate_insurance": 2.0})
        with freeze_time("2026-09-20 12:00:00"):
            version.action_validate()

        late = self._received(datetime.datetime(2026, 9, 10, 9, 0))
        current = self._received(datetime.datetime(2026, 10, 5, 9, 0))
        self.assertFalse(late.risk_coverage_invoiced)
        october = self._generate(self.contract, OCT)

        current_line = self._current(october)
        self.assertAlmostEqual(current_line.price_subtotal, 10.0, places=2)
        self.assertEqual(current.risk_coverage_invoice_line_id, current_line)
        late_line = self._late(october, SEP[0])
        self.assertEqual(len(late_line), 1)
        self.assertAlmostEqual(late_line.price_subtotal, 10.0, places=2)
        self.assertIn("September 2026", late_line.name)
        self.assertEqual(late_line.wms_billing_code, "RISK")
        self.assertTrue(late.risk_coverage_invoiced)
        self.assertEqual(late.risk_coverage_invoice_line_id, late_line)

        self.assertFalse(self._generate(self.contract, NOV))

    def test_first_version_validated_after_the_reception_prices_the_late_line(self):
        self.env.company.wms_taux_assurance = 0.3
        contract = self._late_contract("QA Late Risk first version")
        contract.wms_risk_coverage_rate = 0.5
        risk_line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "Couverture du risque",
                "qty_type": "wms_insurance",
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        pallet = create_received_pallets(
            self.env["wms.pallet"],
            [
                {
                    "owner_id": contract.partner_id.id,
                    "product_id": self.product.id,
                    "carton_qty": 1,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "declared_value": 1000.0,
                    "reception_datetime": datetime.datetime(2026, 9, 10, 9, 0),
                    "company_id": self.env.company.id,
                }
            ],
        )
        # Sans tarif de couverture, septembre ne la facture pas.
        self.assertFalse(self._generate(contract, SEP))
        # La première version vaut depuis toujours : septembre compris.
        with freeze_time("2026-10-02 12:00:00"):
            self.env["wms.tariff.config"].create(
                {
                    "contract_id": contract.id,
                    "tariff_model": "insurance",
                    "rate_insurance": 0.5,
                }
            ).action_validate()

        late_line = self._late(self._generate(contract, OCT), SEP[0])
        self.assertEqual(late_line.contract_line_id, risk_line)
        self.assertAlmostEqual(late_line.price_subtotal, 5.0, places=2)
        self.assertAlmostEqual(pallet.risk_coverage_amount, 5.0, places=2)
        self.assertEqual(pallet.risk_coverage_invoice_line_id, late_line)

    def test_an_invoiced_pallet_keeps_its_invoiced_amount(self):
        self.env.company.wms_taux_assurance = 0.3
        invoiced = self._received(datetime.datetime(2026, 9, 2, 9, 0))
        september = self._generate(self.contract, SEP)
        self.assertAlmostEqual(september.amount_untaxed, 10.0, places=2)
        # Le contrat ne couvre plus septembre : relu, son taux serait celui de
        # la société.
        self.contract.wms_date_start = OCT[0]
        current = self._received(datetime.datetime(2026, 10, 5, 9, 0))
        (invoiced | current)._wms_refresh_risk_coverage_amount()
        self.assertAlmostEqual(invoiced.risk_coverage_amount, 10.0, places=2)
        october = self._generate(self.contract, OCT)
        self.assertAlmostEqual(self._current(october).price_subtotal, 10.0, places=2)
        self.assertAlmostEqual(invoiced.risk_coverage_amount, 10.0, places=2)
        self.assertEqual(
            invoiced.risk_coverage_invoice_line_id.move_id, september
        )

    def test_pallet_received_before_the_contract_start_is_not_billed(self):
        before = self._received(datetime.datetime(2026, 8, 20, 9, 0))
        self.assertFalse(self._generate(self.contract, OCT))
        self.assertFalse(before.risk_coverage_invoiced)


@tagged("post_install", "-at_install")
class TestServiceHistoryMigration(LateEntriesCase):
    """La mise à jour rattache l'historique facturé : rien n'est refacturé."""

    def test_events_of_invoiced_periods_are_marked_billed(self):
        contract = self._late_contract("QA Late History", start=AUG[0])
        film = self._catalog("QA_HIST_FILM", "Filmage")
        self._service_line(contract, film, 40.0)
        counted = self._service_event(contract, film, date=datetime.date(2026, 9, 5))
        september = self._generate(contract, SEP)
        # Confirmée après la facture, avant la mise à jour : la facture de
        # septembre est réputée l'avoir portée.
        confirmed_after = self._service_event(
            contract, film, date=datetime.date(2026, 9, 20)
        )
        # Août n'a pas de facture : rien ne la rattache.
        august = self._service_event(contract, film, date=datetime.date(2026, 8, 20))
        cancelled_contract = self._late_contract("QA Late Cancelled", start=AUG[0])
        self._service_line(cancelled_contract, film, 40.0)
        self._service_event(cancelled_contract, film, date=datetime.date(2026, 9, 5))
        cancelled = self._generate(cancelled_contract, SEP)
        cancelled.button_cancel()
        cancelled_event = self._service_event(
            cancelled_contract, film, date=datetime.date(2026, 9, 9)
        )
        # Avant la mise à jour, aucun lien n'existait.
        self.env.flush_all()
        self.env.cr.execute("UPDATE wms_service_event SET invoice_line_id = NULL")
        self.env.invalidate_all()

        Event = self.env["wms.service.event"]
        linked = Event._wms_link_invoiced_history()

        self.assertEqual(linked, counted | confirmed_after)
        self.assertEqual(counted.invoice_line_id, september.invoice_line_ids)
        self.assertEqual(confirmed_after.invoice_line_id, september.invoice_line_ids)
        self.assertFalse(august.invoice_line_id)
        self.assertFalse(cancelled_event.invoice_line_id)
        self.assertFalse(Event._wms_link_invoiced_history(), "rejouable sans effet")

        october = self._generate(contract, OCT)
        self.assertFalse(self._late(october, SEP[0]))
        self.assertEqual(self._late(october, AUG[0]).quantity, 1.0)
