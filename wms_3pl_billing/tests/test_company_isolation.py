# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""Isolation par société de l'assiette facturable et des prestations.

Un utilisateur ne voit l'assiette du stock facturable et les prestations
accessoires que des sociétés qui lui sont permises, comme tout autre
enregistrement lié à une société. La facture de sa société, elle, se calcule
comme avant : la mesure de l'assiette tourne élevée (``sudo``) et ne lit que la
société du contrat.
"""
import datetime

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase

from .common_received_pallets import create_received_pallets


def _wms_category_vals(env):
    """Catégorie sanitaire, uniquement là où le champ existe (wms_onssa_ma)."""
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


@tagged("post_install", "-at_install")
class TestBillingCompanyIsolation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Société B isolation"})
        # Un même client, sous contrat dans les deux sociétés.
        cls.owner = cls.env["res.partner"].create({"name": "Client des deux sociétés"})
        cls.stored_product = cls.env["product.product"].create(
            {
                "name": "Article isolation",
                "type": "consu",
                "is_storable": True,
                **_wms_category_vals(cls.env),
            }
        )
        cls.service_product = cls.env["product.product"].create(
            {"name": "Prestation isolation", "type": "service", **_wms_category_vals(cls.env)}
        )
        cls.contract_a, cls.contract_b = cls.env["contract.contract"].create(
            [
                {
                    "name": "Contrat %s" % company.name,
                    "partner_id": cls.owner.id,
                    "company_id": company.id,
                }
                for company in (cls.company_a, cls.company_b)
            ]
        )
        # Le contrat de A est approuvé et tarifé : sa facture peut se calculer.
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.contract_a.action_wms_validate()
        cls.tariff_a, cls.tariff_b = cls.env["wms.tariff.config"].create(
            [
                {
                    "contract_id": contract.id,
                    "tariff_model": "storage",
                    "rate_storage": 260.0,
                    "late_rule": "none",
                }
                for contract in (cls.contract_a, cls.contract_b)
            ]
        )
        cls.tariff_a.action_validate()
        cls.period_start = datetime.date(2026, 5, 1)
        cls.period_end = datetime.date(2026, 5, 31)
        dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        create_received_pallets(
            cls.env["wms.pallet"],
            [
                {
                    "owner_id": cls.owner.id,
                    "product_id": cls.stored_product.id,
                    "dimension_id": dimension.id,
                    "reception_datetime": datetime.datetime(2026, 4, 15, 8, 0),
                    "company_id": company.id,
                }
                for company in (cls.company_a, cls.company_a, cls.company_b)
            ],
        )
        Basis = cls.env["wms.billing.stock.basis"]
        cls.basis_a = Basis._wms_measure_period(cls.contract_a, cls.period_start, cls.period_end)
        cls.basis_b = Basis._wms_measure_period(cls.contract_b, cls.period_start, cls.period_end)

        cls.catalog = cls.env["wms.service.catalog"].create(
            {"code": "QA_ISOLATION", "name": "Filmage isolation"}
        )
        cls.event_a, cls.event_b = cls.env["wms.service.event"].create(
            [
                {
                    "catalog_id": cls.catalog.id,
                    "contract_id": contract.id,
                    "date": datetime.date(2026, 5, 12),
                }
                for contract in (cls.contract_a, cls.contract_b)
            ]
        )
        line_vals = {
            "contract_id": cls.contract_a.id,
            "product_id": cls.service_product.id,
            "recurring_rule_type": "monthly",
            "recurring_interval": 1,
            "date_start": cls.period_start,
        }
        cls.storage_line, cls.service_line = cls.env["contract.line"].create(
            [
                dict(line_vals, name="Entreposage", qty_type="wms_storage", quantity=1.0),
                dict(
                    line_vals,
                    name="Filmage",
                    qty_type="wms_service",
                    wms_service_catalog_id=cls.catalog.id,
                ),
            ]
        )
        # Facturation, limitée à la société A.
        cls.user_a = new_test_user(
            cls.env,
            login="billing_isolation_a",
            groups="base.group_user,wms_security.group_finance",
            company_id=cls.company_a.id,
            company_ids=[Command.set(cls.company_a.ids)],
        )

    def test_fixture_has_rows_in_both_companies(self):
        self.assertEqual(len(self.basis_a), 2)
        self.assertEqual(len(self.basis_b), 1)
        self.assertEqual(self.basis_b.company_id, self.company_b)
        self.assertEqual(self.event_b.company_id, self.company_b)

    def test_basis_of_another_company_is_out_of_reach(self):
        Basis = self.env["wms.billing.stock.basis"].with_user(self.user_a)
        mine = self.basis_a | self.basis_b
        self.assertEqual(Basis.search([("id", "in", mine.ids)]), self.basis_a)
        with self.assertRaises(AccessError):
            self.basis_b.with_user(self.user_a).read(["pallet_name"])

    def test_service_events_of_another_company_are_out_of_reach(self):
        Event = self.env["wms.service.event"].with_user(self.user_a)
        both = self.event_a | self.event_b
        self.assertEqual(Event.search([("id", "in", both.ids)]), self.event_a)
        with self.assertRaises(AccessError):
            self.event_b.with_user(self.user_a).read(["quantity"])
        with self.assertRaises(AccessError):
            self.event_b.with_user(self.user_a).write({"quantity": 5.0})
        self.assertEqual(self.event_b.quantity, 1.0)

    def test_tariffs_of_another_company_are_out_of_reach(self):
        """Un tarif suit la société de son contrat, comme le contrat lui-même."""
        Tariff = self.env["wms.tariff.config"].with_user(self.user_a)
        both = self.tariff_a | self.tariff_b
        self.assertEqual(Tariff.search([("id", "in", both.ids)]), self.tariff_a)
        with self.assertRaises(AccessError):
            self.tariff_b.with_user(self.user_a).read(["rate_storage"])

    def test_a_tariff_cannot_be_put_on_another_company_contract(self):
        """La règle ne filtre qu'avant l'écriture : un brouillon de A ne se
        rattache pas au contrat de B, et ne s'y crée pas."""
        Tariff = self.env["wms.tariff.config"].with_user(self.user_a)
        vals = {"tariff_model": "storage", "rate_storage": 999.0, "late_rule": "none"}
        with self.assertRaises(AccessError):
            Tariff.create(dict(vals, contract_id=self.contract_b.id))
        # Un autre client : un seul contrat facturant par client et société.
        owner_c = self.env["res.partner"].create({"name": "Client C isolation"})
        contract_c = self.env["contract.contract"].create(
            {"name": "Contrat C", "partner_id": owner_c.id, "company_id": self.company_a.id}
        )
        draft = Tariff.create(dict(vals, contract_id=contract_c.id))
        with self.assertRaises(AccessError):
            draft.write({"contract_id": self.contract_b.id})
        self.assertEqual(draft.contract_id, contract_c)

    def test_a_service_cannot_be_put_on_another_company_contract(self):
        """La règle ne filtre qu'avant l'écriture : une prestation de A ne passe
        pas au contrat de B, facturée par B, et ne s'y crée pas."""
        proposer_a = new_test_user(
            self.env,
            login="billing_isolation_proposer_a",
            groups="base.group_user,wms_security.group_tariff_propose",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        Event = self.env["wms.service.event"].with_user(proposer_a)
        with self.assertRaises(AccessError):
            self.event_a.with_user(proposer_a).write({"contract_id": self.contract_b.id})
        self.assertEqual(self.event_a.contract_id, self.contract_a)
        with self.assertRaises(AccessError):
            Event.create({"catalog_id": self.catalog.id, "contract_id": self.contract_b.id})
        # Un autre contrat de A : la prestation y passe.
        owner_c = self.env["res.partner"].create({"name": "Client C prestation"})
        contract_c = self.env["contract.contract"].create(
            {"name": "Contrat C", "partner_id": owner_c.id, "company_id": self.company_a.id}
        )
        self.event_a.with_user(proposer_a).write({"contract_id": contract_c.id})
        self.assertEqual(self.event_a.contract_id, contract_c)
        created = Event.create({"catalog_id": self.catalog.id, "contract_id": contract_c.id})
        self.assertEqual(created.company_id, self.company_a)
        # Le superutilisateur garde la main.
        self.event_a.write({"contract_id": self.contract_b.id})
        self.assertEqual(self.event_a.company_id, self.company_b)

    def test_a_service_cites_only_pallets_and_pickings_of_its_company(self):
        """Une prestation de A ne cite ni une palette ni un bon de B, même écrite
        par le serveur."""
        Pallet = self.env["wms.pallet"]
        pallet_a = Pallet.search([("company_id", "=", self.company_a.id)], limit=1)
        pallet_b = Pallet.search([("company_id", "=", self.company_b.id)], limit=1)
        picking_type_b = self.env["stock.picking.type"].search(
            [("code", "=", "incoming"), ("company_id", "=", self.company_b.id)], limit=1
        )
        picking_b = self.env["stock.picking"].create(
            {"picking_type_id": picking_type_b.id, "company_id": self.company_b.id}
        )
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.event_a.write({"pallet_id": pallet_b.id})
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.event_a.write({"picking_id": picking_b.id})
        vals = {"catalog_id": self.catalog.id, "contract_id": self.contract_a.id}
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.env["wms.service.event"].create(dict(vals, pallet_id=pallet_b.id))
        self.event_a.write({"pallet_id": pallet_a.id})
        self.assertEqual(self.event_a.pallet_id, pallet_a)
        # Passée au contrat de B, la prestation emporterait la palette de A.
        with self.assertRaisesRegex(UserError, "company inconsistencies"):
            self.event_a.write({"contract_id": self.contract_b.id})
        self.assertEqual(self.event_a.contract_id, self.contract_a)
        # Ni quand c'est le contrat qui passe dans la société B. Un brouillon
        # d'un autre client, pour que ni la devise ni le chevauchement des
        # contrats ne refusent avant ; le message nomme la palette : le refus
        # vient bien de la prestation.
        owner_d = self.env["res.partner"].create({"name": "Client D"})
        contract_d = self.env["contract.contract"].create(
            {"name": "Contrat D", "partner_id": owner_d.id, "company_id": self.company_a.id}
        )
        event_d = self.env["wms.service.event"].create(
            {"catalog_id": self.catalog.id, "contract_id": contract_d.id, "pallet_id": pallet_a.id}
        )
        with self.assertRaisesRegex(UserError, r"company inconsistencies[\s\S]*pallet_id"):
            contract_d.write(
                {
                    "company_id": self.company_b.id,
                    "manual_currency_id": self.company_b.currency_id.id,
                }
            )
        self.assertEqual(event_d.company_id, self.company_a)

    def test_a_contract_does_not_move_to_a_company_out_of_reach(self):
        """Un contrat brouillon ne passe pas dans une société où son auteur ne
        travaille pas : ses prestations, de société liée, l'y suivraient."""
        manager_a = new_test_user(
            self.env,
            login="billing_isolation_manager_a",
            groups="base.group_user,account.group_account_manager",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        owner_d = self.env["res.partner"].create({"name": "Client D prestation"})
        contract_d = self.env["contract.contract"].create(
            {"name": "Contrat D", "partner_id": owner_d.id, "company_id": self.company_a.id}
        )
        event_d = self.env["wms.service.event"].create(
            {"catalog_id": self.catalog.id, "contract_id": contract_d.id}
        )
        with self.assertRaises(AccessError):
            contract_d.with_user(manager_a).write({"company_id": self.company_b.id})
        self.assertEqual(event_d.company_id, self.company_a)
        # Dans les sociétés choisies, le changement reste possible.
        manager_a.company_ids = [Command.set((self.company_a | self.company_b).ids)]
        contract_d.with_user(manager_a).with_context(
            allowed_company_ids=(self.company_a | self.company_b).ids
        ).write({"company_id": self.company_b.id})
        self.assertEqual(event_d.company_id, self.company_b)

    def test_a_service_company_cannot_be_written_directly(self):
        """Le champ lié en lecture seule n'a pas d'inverse : une société écrite
        directement serait gardée sans toucher au contrat."""
        proposer_a = new_test_user(
            self.env,
            login="billing_isolation_proposer_direct",
            groups="base.group_user,wms_security.group_tariff_propose",
            company_id=self.company_a.id,
            company_ids=[Command.set(self.company_a.ids)],
        )
        event = self.event_a.with_user(proposer_a)
        with self.assertRaises(AccessError):
            event.write({"company_id": self.company_b.id})
        self.assertEqual(self.event_a.company_id, self.company_a)
        # À la création, la société passée ne l'emporte pas sur le contrat.
        created = event.create(
            {
                "catalog_id": self.catalog.id,
                "contract_id": self.contract_a.id,
                "company_id": self.company_b.id,
            }
        )
        created.invalidate_recordset(["company_id"])
        self.assertEqual(created.company_id, self.company_a)
        event.write({"company_id": self.company_a.id})
        self.assertEqual(self.event_a.company_id, self.company_a)

    def test_selected_companies_decide_what_is_visible(self):
        """Une utilisatrice des deux sociétés ne voit que celles qu'elle a cochées."""
        user_ab = new_test_user(
            self.env,
            login="billing_isolation_ab",
            groups="base.group_user,wms_security.group_finance",
            company_id=self.company_a.id,
            company_ids=[Command.set((self.company_a | self.company_b).ids)],
        )
        both = self.event_a | self.event_b
        Event = self.env["wms.service.event"].with_user(user_ab)
        only_a = Event.with_context(allowed_company_ids=self.company_a.ids)
        self.assertEqual(only_a.search([("id", "in", both.ids)]), self.event_a)
        all_allowed = Event.with_context(
            allowed_company_ids=(self.company_a | self.company_b).ids
        )
        self.assertEqual(all_allowed.search([("id", "in", both.ids)]), both)

    def test_billing_of_company_a_is_unchanged(self):
        """La quantité facturée à A se calcule pareil, par l'utilisateur de A."""
        args = (self.period_start, self.period_end, self.period_end)
        self.assertEqual(self.storage_line._get_quantity_to_invoice(*args), 2.0)
        self.assertEqual(
            self.storage_line.with_user(self.user_a)._get_quantity_to_invoice(*args), 2.0
        )
        period = [("date", ">=", self.period_start), ("date", "<=", self.period_end)]
        self.assertEqual(self.service_line._wms_unbilled_service_events(period), self.event_a)
        self.assertEqual(
            self.service_line.with_user(self.user_a)._wms_unbilled_service_events(period),
            self.event_a,
        )

    def _non_validator_of_both_companies(self, login):
        """Gestionnaire comptable des deux sociétés, sans validation des tarifs."""
        user = new_test_user(
            self.env,
            login=login,
            groups="base.group_user,account.group_account_manager",
            company_id=self.company_a.id,
            company_ids=[Command.set((self.company_a | self.company_b).ids)],
        )
        self.assertFalse(user.has_group("wms_security.group_tariff_validate"))
        self.assertNotEqual(self.contract_a.x_wms_validation_state, "draft")
        return self.contract_a.with_user(user).with_context(
            allowed_company_ids=(self.company_a | self.company_b).ids
        )

    def test_an_approved_contract_keeps_its_company_without_validator(self):
        """Réécrire la société actuelle d'un contrat approuvé ne change rien :
        ce n'est pas un changement de société, il n'est pas refusé."""
        contract = self._non_validator_of_both_companies("billing_same_company_alone")
        contract.write({"company_id": self.company_a.id})
        self.assertEqual(self.contract_a.company_id, self.company_a)

    def test_an_approved_contract_keeps_its_company_with_another_field(self):
        """La société inchangée, écrite avec un autre champ permis, passe aussi."""
        contract = self._non_validator_of_both_companies("billing_same_company_name")
        contract.write({"company_id": self.company_a.id, "name": "Contrat A renommé"})
        self.assertEqual(self.contract_a.name, "Contrat A renommé")
        self.assertEqual(self.contract_a.company_id, self.company_a)

    def test_an_approved_contract_does_not_change_company_without_validator(self):
        """Un vrai changement de société d'un contrat approuvé reste réservé
        aux validateurs des tarifs, même vers une société permise."""
        contract = self._non_validator_of_both_companies("billing_other_company")
        with self.assertRaisesRegex(AccessError, "Only tariff validators may change"):
            contract.write({"company_id": self.company_b.id})
        self.assertEqual(self.contract_a.company_id, self.company_a)

    def test_two_approved_contracts_written_at_once_compare_each_company(self):
        """Écrits ensemble, deux contrats approuvés de A gardent leur société
        sans refus ; les passer ensemble en B reste réservé aux validateurs."""
        owner_e = self.env["res.partner"].create({"name": "Client E second contrat"})
        contract_e = self.env["contract.contract"].create(
            {"name": "Contrat E", "partner_id": owner_e.id, "company_id": self.company_a.id}
        )
        contract_e.action_wms_validate()
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract_e.id,
                "tariff_model": "storage",
                "rate_storage": 260.0,
                "late_rule": "none",
            }
        ).action_validate()
        self.assertNotEqual(contract_e.x_wms_validation_state, "draft")
        pair = self._non_validator_of_both_companies("billing_two_contracts") | contract_e
        both = self.contract_a | contract_e

        pair.write({"company_id": self.company_a.id})
        self.assertEqual(both.mapped("company_id"), self.company_a)

        with self.assertRaisesRegex(AccessError, "Only tariff validators may change"):
            pair.write({"company_id": self.company_b.id})
        self.assertEqual(both.mapped("company_id"), self.company_a)
