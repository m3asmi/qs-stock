# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-076 — Services accessoires et règle d'affichage des lignes à zéro.

Couvre :
- FLOW-076 / INV-111 : une prestation tarifée à zéro au contrat et rendue reste
  visible sur la facture ; une prestation absente du contrat n'y figure jamais.
- INV-112 : toute ligne de service naît d'un événement daté, rattaché à un
  client et à un auteur — jamais d'un calcul.
- INV-113 : un service accessoire est toujours en rubrique B.
- FLOW-077 : la re-palettisation propose ses prestations, l'opérateur confirme
  ou écarte.
- Régression : la garde « qty != 0 » reste en place pour STO, STO-LW, HAND et
  RISK — relâchée pour tous, elle produirait des lignes vides sur chaque
  facture.

Frontière : la reconstitution de palette appartient à ``wms_pallet``
(TASK-052) — lue ici, jamais réécrite. La structure A/B appartient à
TASK-075 — lue ici, jamais réécrite.

Les douze prestations livrées (Test Requirement 1) et le choix des deux
prestations proposées à la re-palettisation sont la donnée du déploiement : vérifiés
dans la recette du déploiement. Ici, chaque test crée
les prestations qu'il facture.
"""
import datetime

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common_invoice_generation import TestWmsInvoiceGenerationBase


class ServiceAccessoireMixin(TestWmsInvoiceGenerationBase):
    """Fixtures partagées : un contrat de services, ses lignes, ses événements."""

    def _catalog(self, code, name, **values):
        """Une prestation créée par le test, jamais une prestation livrée.

        Le catalogue livré est la donnée du déploiement : il peut changer de module ou
        de contenu sans que le comportement testé ici ne change.
        """
        return self.env["wms.service.catalog"].create(
            {"code": code, "name": name, **values}
        )

    def _service_owner(self, name):
        """Un client neuf : pas de snapshot, pas de picking, pas de palette.

        Indispensable pour isoler SERV : ``self.owner`` porte déjà 21 palettes
        de snapshot, et une ligne d'entreposage viendrait polluer chaque
        assertion sur le nombre de lignes de facture.
        """
        return self.env["res.partner"].create(
            {"name": name}
        )

    def _service_contract(self, name, owner, contract_type=None):
        values = {
            "name": name,
            "partner_id": owner.id,
            "company_id": self.env.company.id,
        }
        if contract_type == "forfaitaire":
            values["wms_contract_type"] = "forfaitaire"
        contract = self.env["contract.contract"].create(values)
        contract.action_wms_validate()
        return contract

    def _service_line(self, contract, catalog, price_unit):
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
            }
        )

    def _service_event(self, contract, catalog, **overrides):
        values = {
            "catalog_id": catalog.id,
            "contract_id": contract.id,
            "date": datetime.date(2026, 5, 12),
            "quantity": 1.0,
        }
        values.update(overrides)
        return self.env["wms.service.event"].create(values)

    def _generate(self, contract, period=None):
        period_start, period_end = period or (self.period_start, self.period_end)
        return self.env["contract.contract"]._generate_invoice_draft(
            contract, period_start, period_end
        )


@tagged("post_install", "-at_install")
class TestWmsServiceCatalogData(ServiceAccessoireMixin):
    """Le code d'une prestation est unique dans le catalogue."""

    def test_service_code_is_unique(self):
        film = self._catalog("QA_FILM", "Filmage")
        self.assertEqual(film.code, "QA_FILM")
        with self.assertRaises(Exception), self.env.cr.savepoint(), mute_logger(
            "odoo.sql_db"
        ):
            self.env["wms.service.catalog"].create(
                {"name": "Doublon de filmage", "code": "QA_FILM"}
            )


@tagged("post_install", "-at_install")
class TestWmsServiceZeroLineRule(ServiceAccessoireMixin):
    """FLOW-076 / INV-111 — la ligne à zéro reste visible, l'absente reste absente."""

    def setUp(self):
        super().setUp()
        self.service_owner = self._service_owner("QA SERV Owner")
        self.contract = self._service_contract("QA SERV Contract", self.service_owner)
        self.film = self._catalog("QA_FILM", "Filmage / reconditionnement")
        self.special_handling = self._catalog(
            "QA_HANDLING_SPECIAL", "Manutention spéciale"
        )

    def test_zero_priced_rendered_service_stays_on_the_invoice(self):
        """Filmage tarifé 0 DH et rendu → « Filmage, 1, 0,00 DH » présente.

        Chemin d'erreur : supprimer la ligne « parce qu'elle est
        nulle » viole la règle d'affichage. La garde ``qty != 0`` de
        ``_generate_invoice_draft_atomic`` produirait exactement ce défaut si
        elle s'appliquait aux prestations accessoires.
        """
        film_line = self._service_line(self.contract, self.film, 0.0)
        self._service_event(self.contract, self.film)
        # Manutention spéciale rendue elle aussi, mais absente du contrat.
        self._service_event(self.contract, self.special_handling, quantity=2.0)

        move = self._generate(self.contract)
        self.assertTrue(move, "la facture doit exister malgré un total à zéro")
        self.assertEqual(len(move.invoice_line_ids), 1)
        line = move.invoice_line_ids
        self.assertEqual(line.contract_line_id, film_line)
        self.assertEqual(line.wms_billing_code, "SERV")
        self.assertAlmostEqual(line.quantity, 1.0, places=2)
        self.assertAlmostEqual(line.price_unit, 0.0, places=2)
        self.assertAlmostEqual(line.price_subtotal, 0.0, places=2)

    def test_service_absent_from_the_contract_is_never_invoiced(self):
        """INV-111, seconde moitié — l'absence est structurelle.

        Aucune ligne de contrat ne tarife la manutention spéciale : il n'y a
        donc rien à filtrer sur un montant, la prestation ne peut pas
        atteindre la facture.
        """
        self._service_line(self.contract, self.film, 40.0)
        self._service_event(self.contract, self.film)
        self._service_event(self.contract, self.special_handling, quantity=3.0)

        move = self._generate(self.contract)
        self.assertEqual(len(move.invoice_line_ids), 1)
        self.assertEqual(
            move.invoice_line_ids.contract_line_id.wms_service_catalog_id, self.film
        )
        self.assertFalse(
            move.invoice_line_ids.filtered(
                lambda inv_line: inv_line.contract_line_id.wms_service_catalog_id
                == self.special_handling
            )
        )
        self.assertAlmostEqual(move.amount_untaxed, 40.0, places=2)

    def test_month_without_any_service_produces_no_zero_line(self):
        """Cas limite — l'absence de prestation n'est pas une
        prestation gratuite : aucune ligne, et surtout pas une ligne à zéro."""
        self._service_line(self.contract, self.film, 40.0)
        self.assertFalse(self._generate(self.contract))

    def test_show_when_zero_false_omits_the_zero_line(self):
        """Open Question — la seconde lecture du « si libre non »
        est paramétrable par prestation, sans redéveloppement."""
        self.film.show_when_zero = False
        self._service_line(self.contract, self.film, 0.0)
        self._service_event(self.contract, self.film)
        self.assertFalse(self._generate(self.contract))

    def test_zero_priced_service_is_rubric_b_on_a_forfait_contract(self):
        """INV-113 — la rubrique se lit sur la nature de la ligne, jamais sur
        son montant : à zéro DH, le service reste en rubrique B."""
        forfait_contract = self._service_contract(
            "QA SERV Forfait", self.service_owner, contract_type="forfaitaire"
        )
        self._service_line(forfait_contract, self.film, 0.0)
        self._service_event(forfait_contract, self.film)

        move = self._generate(forfait_contract)
        self.assertEqual(len(move.invoice_line_ids), 1)
        self.assertEqual(move.invoice_line_ids.wms_billing_code, "SERV")
        self.assertEqual(move.invoice_line_ids.wms_invoice_rubric, "B")
        self.assertAlmostEqual(move.invoice_line_ids.price_subtotal, 0.0, places=2)

    def test_non_forfaitaire_contract_bills_services_without_rubric(self):
        """Cas limite — les services se facturent aussi hors
        forfait, simplement sans notion de rubrique."""
        self._service_line(self.contract, self.film, 40.0)
        self._service_event(self.contract, self.film, quantity=3.0)

        move = self._generate(self.contract)
        self.assertEqual(move.invoice_line_ids.wms_billing_code, "SERV")
        self.assertFalse(move.invoice_line_ids.wms_invoice_rubric)
        self.assertAlmostEqual(move.amount_untaxed, 120.0, places=2)

    def test_service_added_by_wms_to_the_catalog_is_billable(self):
        """Cas limite — la douzième entrée est un patron : une
        prestation ajoutée par l'entrepôt se facture sans redéveloppement."""
        added = self.env["wms.service.catalog"].create(
            {
                "name": "Comptage contradictoire",
                "code": "RECOUNT",
                "unit_label": "Opération",
                "trigger_label": "Demande client",
            }
        )
        self._service_line(self.contract, added, 75.0)
        self._service_event(self.contract, added, quantity=2.0)

        move = self._generate(self.contract)
        self.assertAlmostEqual(move.amount_untaxed, 150.0, places=2)
        self.assertEqual(move.invoice_line_ids.wms_billing_code, "SERV")


@tagged("post_install", "-at_install")
class TestWmsServiceEventEvidence(ServiceAccessoireMixin):
    """INV-112 — aucune ligne de service ne naît d'un calcul."""

    def setUp(self):
        super().setUp()
        self.service_owner = self._service_owner("QA SERV Evidence Owner")
        self.contract = self._service_contract(
            "QA SERV Evidence Contract", self.service_owner
        )
        self.film = self._catalog("QA_FILM", "Filmage / reconditionnement")
        self.film_line = self._service_line(self.contract, self.film, 10.0)

    def test_service_event_requires_date_client_and_author(self):
        """Les trois attributs d'INV-112 sont requis par le modèle : aucune
        prestation ne peut exister détachée, donc aucune ne peut être
        facturée détachée."""
        fields_ = self.env["wms.service.event"]._fields
        for name in ("date", "contract_id", "user_id", "catalog_id"):
            with self.subTest(field=name):
                self.assertTrue(fields_[name].required)
        with self.assertRaises(Exception), self.env.cr.savepoint(), mute_logger(
            "odoo.sql_db"
        ):
            self.env["wms.service.event"].create({"catalog_id": self.film.id})

    def test_author_is_recorded_on_the_event(self):
        event = self._service_event(self.contract, self.film)
        self.assertEqual(event.user_id, self.env.user)
        self.assertEqual(event.partner_id, self.service_owner)

    def test_only_confirmed_events_of_the_period_are_billed(self):
        self._service_event(self.contract, self.film, quantity=4.0)
        self._service_event(
            self.contract, self.film, quantity=100.0, state="proposed"
        )
        self._service_event(
            self.contract, self.film, quantity=100.0, state="discarded"
        )
        self._service_event(
            self.contract,
            self.film,
            quantity=100.0,
            date=datetime.date(2026, 4, 30),
        )
        self._service_event(
            self.contract,
            self.film,
            quantity=100.0,
            date=datetime.date(2026, 6, 1),
        )
        self.assertAlmostEqual(
            self.film_line._qty_services(self.period_start, self.period_end),
            4.0,
            places=2,
        )
        move = self._generate(self.contract)
        current = move.invoice_line_ids.filtered(lambda line: not line.wms_origin_month)
        self.assertAlmostEqual(current.price_subtotal, 40.0, places=2)
        # Le contrat n'a pas de date de début : la prestation d'avril, jamais
        # facturée, arrive sur sa propre ligne (décision du 11 octobre 2026).
        april = move.invoice_line_ids - current
        self.assertEqual(april.wms_origin_month, datetime.date(2026, 4, 1))
        self.assertAlmostEqual(april.quantity, 100.0, places=2)

    def test_event_of_another_contract_is_not_billed_here(self):
        """Le rapprochement se fait sur le contrat, jamais sur le seul client :
        un client à deux contrats serait sinon facturé deux fois."""
        other_contract = self._service_contract(
            "QA SERV Second Contract", self.service_owner
        )
        # Deux contrats de facturation actifs du même client se succèdent.
        self.contract.wms_date_end = self.period_end
        other_contract.wms_date_start = self.period_end + datetime.timedelta(days=1)
        self._service_line(other_contract, self.film, 10.0)
        self._service_event(other_contract, self.film, quantity=7.0)

        self.assertAlmostEqual(
            self.film_line._qty_services(self.period_start, self.period_end),
            0.0,
            places=2,
        )
        self.assertFalse(self._generate(self.contract))

    def test_service_line_without_a_catalog_service_is_refused(self):
        """Une ligne SERV muette facturerait zéro pour toujours, en silence —
        une prestation rendue non facturée est une perte sèche."""
        with self.assertRaises(ValidationError):
            self.env["contract.line"].create(
                {
                    "contract_id": self.contract.id,
                    "product_id": self.product.id,
                    "name": "Service sans prestation",
                    "qty_type": "wms_service",
                    "price_unit": 10.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": self.period_start,
                }
            )

    def test_two_lines_for_the_same_service_are_refused(self):
        """Deux lignes agrégeraient les mêmes prestations rendues : le client
        serait facturé deux fois."""
        with self.assertRaises(ValidationError):
            self._service_line(self.contract, self.film, 20.0)

    def test_negative_quantity_is_refused(self):
        with self.assertRaises(Exception), self.env.cr.savepoint(), mute_logger(
            "odoo.sql_db"
        ):
            self._service_event(self.contract, self.film, quantity=-1.0)


@tagged("post_install", "-at_install")
class TestWmsServiceZeroGuardRegression(ServiceAccessoireMixin):
    """Régression — la garde « qty != 0 » n'est relâchée que pour SERV.

    Relâchée pour tous, elle émettrait une ligne d'entreposage, de manutention
    et de couverture du risque à zéro sur chaque facture de chaque client.
    """

    def setUp(self):
        super().setUp()
        self.zero_owner = self._service_owner("QA Zero Guard Owner")
        self.zero_contract = self._service_contract(
            "QA Zero Guard Contract", self.zero_owner
        )
        # Un contrat qui facture la couverture a un taux positif : la
        # quantité reste nulle faute de palettes, pas faute de taux.
        self.zero_contract.wms_risk_coverage_rate = 1.0
        for tariff_model, values in (
            ("storage", {"rate_storage": 10.0, "late_rule": "none"}),
            ("handling", {"rate_handling_in": 20.0, "rate_handling_out": 20.0}),
            ("insurance", {"rate_insurance": 0.17}),
            ("forfait", {"forfait_amount": 0.0, "forfait_threshold": 0.0}),
        ):
            self.env["wms.tariff.config"].create(
                {
                    "contract_id": self.zero_contract.id,
                    "tariff_model": tariff_model,
                    **values,
                }
            ).action_validate()
        self.zero_lines = self.env["contract.line"].create(
            [
                {
                    "contract_id": self.zero_contract.id,
                    "product_id": self.product.id,
                    "name": name,
                    "qty_type": qty_type,
                    "price_unit": 1.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": self.period_start,
                }
                for name, qty_type in (
                    ("Entreposage", "wms_storage"),
                    ("Manutention", "wms_handling"),
                    ("Couverture du risque", "wms_insurance"),
                    ("Forfait", "wms_forfait"),
                )
            ]
        )
        if "wms.overrun.episode" in self.env:
            # Le contrat, sans date de début, couvre le mois : sa série
            # d'occupation doit être complète, comme le relevé horaire l'aurait
            # produite.
            self.env["wms.occupancy.record"].sudo().action_backfill_occupancy(
                datetime.datetime.combine(self.period_start, datetime.time(0)),
                datetime.datetime.combine(self.period_end, datetime.time(23)),
                owner_ids=[self.zero_owner.id],
            )

    def test_other_qty_types_still_skip_at_zero_quantity(self):
        """STO / HAND / RISK / Forfait à zéro → aucune ligne, donc aucune
        facture. C'est la garde d'origine, laissée intacte."""
        for line in self.zero_lines:
            with self.subTest(qty_type=line.qty_type):
                self.assertAlmostEqual(
                    line._get_quantity_to_invoice(
                        self.period_start, self.period_end, self.period_end
                    ),
                    0.0,
                    places=2,
                )
        self.assertFalse(self._generate(self.zero_contract))

    def test_zero_priced_service_is_the_only_line_emitted_at_zero(self):
        """La même facture, avec une prestation accessoire rendue à tarif nul :
        une seule ligne, la sienne. La relaxation est étroite."""
        film = self._catalog("QA_FILM", "Filmage / reconditionnement")
        film_line = self._service_line(self.zero_contract, film, 0.0)
        self._service_event(self.zero_contract, film)

        move = self._generate(self.zero_contract)
        self.assertTrue(move)
        self.assertEqual(len(move.invoice_line_ids), 1)
        self.assertEqual(move.invoice_line_ids.contract_line_id, film_line)
        self.assertAlmostEqual(move.amount_untaxed, 0.0, places=2)


@tagged("post_install", "-at_install")
class TestWmsRepalletisationProposal(ServiceAccessoireMixin):
    """FLOW-077 — la re-palettisation propose son service."""

    def setUp(self):
        super().setUp()
        self.pallet_owner = self._service_owner("QA Repall Owner")
        self.contract = self._service_contract(
            "QA Repall Contract", self.pallet_owner
        )
        # Seules les deux prestations de ce test sont proposées : celles que
        # le catalogue installé propose (la donnée du déploiement) sont écartées.
        self.env["wms.service.catalog"].search(
            [("propose_on_repalletisation", "=", True)]
        ).write({"propose_on_repalletisation": False})
        self.repalletisation = self._catalog(
            "QA_REPALLETIZE", "Re-palettisation", propose_on_repalletisation=True
        )
        self.pallet_supplied = self._catalog(
            "QA_PALLET_SUPPLIED", "Palette fournie", propose_on_repalletisation=True
        )
        self.repall_line = self._service_line(
            self.contract, self.repalletisation, 25.0
        )
        self.supplied_line = self._service_line(
            self.contract, self.pallet_supplied, 15.0
        )
        # wms.pallet.dimension_id est requis : toute palette de test en
        # porte une, et seul le test des dimensions incompatibles en impose une
        # autre que celle du contrat.
        self.default_dimension = self._dimension("QA Dimension par défaut")
        # Une proposition date la prestation du jour de la reconstitution
        # (défaut du modèle) : la facture de la période courante est donc la
        # seule qui puisse la porter.
        self.current_period = self._billed_month_period()

    def _propose(self, pallet):
        """Proposer la prestation DANS le mois que la facturation couvre.

        La proposition date la prestation du jour (défaut du modèle).
        Depuis que la facturation vise le mois révolu, proposer
        « aujourd'hui » placerait la prestation hors de toute période
        facturable, et le test mesurerait l'absence de facture au lieu de
        la règle qu'il annonce.
        """
        with freeze_time(self.current_period[0] + datetime.timedelta(days=14)):
            return pallet._wms_propose_service_events()

    def _pallet(self, lot_count=1, dimension=None):
        lot_lines = [
            Command.create(
                {
                    "carton_qty": 5,
                    "residual_carton_qty": 5,
                    "expiry_date": datetime.date(2027, 1, 1)
                    + datetime.timedelta(days=index),
                }
            )
            for index in range(lot_count)
        ]
        values = {
            "owner_id": self.pallet_owner.id,
            "product_id": self.product.id,
            "carton_qty": 5 * lot_count,
            "residual_carton_qty": 5 * lot_count,
            "reception_datetime": datetime.datetime(2026, 5, 12, 9, 0, 0),
            "dimension_id": (dimension or self.default_dimension).id,
            "lot_line_ids": lot_lines,
        }
        return self.env["wms.pallet"].create(values)

    def _dimension(self, name):
        return self.env["wms.pallet.dimension"].create(
            {
                "name": name,
                "length_mm": 1200,
                "width_mm": 800,
                "height_mm": 1500,
            }
        )

    def test_multi_lot_pallet_proposes_both_services_with_their_motive(self):
        pallet = self._pallet(lot_count=2)
        proposed = self._propose(pallet)

        self.assertEqual(len(proposed), 2)
        self.assertEqual(
            set(proposed.mapped("catalog_id.code")),
            {"QA_REPALLETIZE", "QA_PALLET_SUPPLIED"},
        )
        self.assertEqual(set(proposed.mapped("state")), {"proposed"})
        self.assertEqual(set(proposed.mapped("motif")), {"multi_lot_dlc"})
        self.assertEqual(set(proposed.mapped("pallet_id")), {pallet})
        self.assertEqual(set(proposed.mapped("contract_id")), {self.contract})

    def test_a_proposal_is_not_invoiced_until_the_operator_confirms(self):
        """« La proposition à la re-palettisation est une proposition » :
        l'automatiser facturerait des reconstitutions décidées par l'entrepôt."""
        pallet = self._pallet(lot_count=2)
        proposed = self._propose(pallet)
        self.assertFalse(self._generate(self.contract, self.current_period))

        proposed.action_confirm()
        move = self._generate(self.contract, self.current_period)
        self.assertEqual(len(move.invoice_line_ids), 2)
        self.assertAlmostEqual(move.amount_untaxed, 40.0, places=2)
        for inv_line in move.invoice_line_ids:
            self.assertAlmostEqual(inv_line.quantity, 1.0, places=2)

    def test_discarded_proposal_is_never_invoiced(self):
        pallet = self._pallet(lot_count=2)
        self._propose(pallet).action_discard()
        self.assertFalse(self._generate(self.contract, self.current_period))

    def test_a_discarded_proposal_can_no_longer_be_confirmed(self):
        """Guide D.4 : une prestation écartée ne se confirme plus ; on en
        saisit une nouvelle si elle a bien été rendue."""
        pallet = self._pallet(lot_count=2)
        discarded = self._propose(pallet)
        discarded.action_discard()
        with self.assertRaisesRegex(
            UserError, "Une prestation écartée ne peut pas être confirmée"
        ):
            discarded.action_confirm()
        self.assertEqual(set(discarded.mapped("state")), {"discarded"})
        self.assertFalse(self._generate(self.contract, self.current_period))

    def test_proposing_twice_does_not_duplicate_the_charge(self):
        pallet = self._pallet(lot_count=2)
        first = self._propose(pallet)
        second = self._propose(pallet)
        self.assertEqual(len(first), 2)
        self.assertFalse(second)
        self.assertEqual(
            self.env["wms.service.event"].search_count(
                [("pallet_id", "=", pallet.id)]
            ),
            2,
        )

    def test_single_lot_conforming_pallet_proposes_nothing(self):
        pallet = self._pallet(lot_count=1)
        self.assertFalse(pallet._wms_repalletisation_motifs())
        self.assertFalse(self._propose(pallet))

    def test_incompatible_dimension_is_its_own_motive(self):
        contractual = self._dimension("QA Euro contractuelle")
        delivered = self._dimension("QA US hors contrat")
        self.contract.wms_pallet_dimension_ids = [Command.set(contractual.ids)]
        pallet = self._pallet(lot_count=1, dimension=delivered)

        self.assertEqual(
            pallet._wms_repalletisation_motifs(), ["dimension_incompatible"]
        )
        proposed = self._propose(pallet)
        self.assertEqual(set(proposed.mapped("motif")), {"dimension_incompatible"})

    def test_contractual_dimension_is_not_a_motive(self):
        contractual = self._dimension("QA Euro contractuelle")
        self.contract.wms_pallet_dimension_ids = [Command.set(contractual.ids)]
        pallet = self._pallet(lot_count=1, dimension=contractual)
        self.assertFalse(pallet._wms_repalletisation_motifs())

    def test_service_on_a_shipped_pallet_is_still_billable(self):
        """Cas limite — la prestation a bien eu lieu ; la palette
        partie depuis ne l'efface pas."""
        pallet = self._pallet(lot_count=2)
        proposed = self._propose(pallet)
        proposed.action_confirm()
        pallet.state = "shipped"

        move = self._generate(self.contract, self.current_period)
        self.assertEqual(len(move.invoice_line_ids), 2)
        self.assertAlmostEqual(move.amount_untaxed, 40.0, places=2)

    def test_proposal_refuses_to_guess_between_two_contracts(self):
        """Facturer la bonne prestation au mauvais contrat est un litige."""
        self._service_contract("QA Repall Second Contract", self.pallet_owner)
        pallet = self._pallet(lot_count=2)
        with self.assertRaises(UserError):
            self._propose(pallet)

    def test_proposal_refuses_a_client_without_contract(self):
        orphan = self._service_owner("QA Repall Orphan")
        pallet = self._pallet(lot_count=2)
        pallet.owner_id = orphan
        with self.assertRaises(UserError):
            self._propose(pallet)
