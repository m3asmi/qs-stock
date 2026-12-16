# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""
Recurring contract integration tests for the full month-end invoice-generation path.

Covers the previously-untested ``_generate_invoice_draft`` /
``action_wms_billing_month_end`` account.move-creation path. This is the
coverage gap that let the ``contract.line`` has-no-``tax_ids`` crash ship:
the existing suite only exercised ``_get_quantity_to_invoice`` (qty math) in
isolation and never reached the draft-invoice builder.

Uses ``AccountTestInvoicingCommon`` so a chart of accounts, journals, income
accounts and sale taxes exist (``product_a`` carries ``taxes_id``).
"""

import ast
import datetime
import importlib.util
import pathlib
from unittest.mock import patch

from psycopg2 import IntegrityError
from psycopg2.extras import Json

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged


from odoo.addons.wms_3pl_billing.models._evidence_capability import (
    with_evidence_write_capability,
)

from odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot import (
    with_snapshot_creation_capability,
)

from .common_invoice_generation import TestWmsInvoiceGenerationBase


def _wms_category_vals(env):
    """Catégorie ONSSA, uniquement là où le champ existe.

    Le champ vient de wms_zone_constraint et devient obligatoire avec wms_onssa_ma ;
    aucun des deux n'est une dépendance de ce module, d'où la double garde.
    """
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


def _backfill_category_on_create(original_create):
    """Wrap ``ProductTemplate.create`` to supply the ONSSA category.

    ``AccountTestInvoicingCommon`` (via ``ProductCommon``, in Odoo core) creates
    its own demo products (``product_a``, ``service_product``, ...) inside
    ``super().setUpClass()``, before this test file gets a chance to pass
    ``wms_zone_category_id`` explicitly — those vals dicts live in Odoo core,
    out of this module's reach. This wrapper posts the same ambient category
    Approach C uses everywhere else, only where the field exists, only for the
    duration of ``setUpClass()``. It is not a model default: nothing changes
    outside this test file's own setup window.
    """

    def _create(self, vals_list):
        if "wms_zone_category_id" in self._fields:
            category = self.env.ref(
                "wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False
            )
            if category:
                items = [vals_list] if isinstance(vals_list, dict) else vals_list
                for vals in items:
                    vals.setdefault("wms_zone_category_id", category.id)
        return original_create(self, vals_list)

    return _create


@tagged("post_install", "-at_install")
class TestWmsInvoiceGeneration(TestWmsInvoiceGenerationBase):
    """End-to-end month-end invoice-generation behavior."""

    def test_generate_invoice_draft_creates_taxed_invoice(self):
        """Full path: a draft out_invoice with the right qty/price/account/taxes.

        RED on the unfixed code (``line.tax_ids`` → AttributeError, no move).
        GREEN after deriving taxes from ``product_id.taxes_id``.
        """
        self._validate_and_confirm()

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

        # A draft customer invoice was created for the owner.
        self.assertTrue(move, "No invoice was created (expected a draft account.move)")
        self.assertEqual(move.move_type, "out_invoice")
        self.assertEqual(move.state, "draft")
        self.assertEqual(move.partner_id, self.owner)
        self.assertEqual(move.company_id, self.contract.company_id)
        self.assertEqual(move.currency_id, self.contract.company_id.currency_id)
        self.assertEqual(move.x_wms_validation_state, "draft")
        self.assertEqual(move.x_wms_contract_id, self.contract)

        # Exactly one billable invoice line.
        inv_lines = move.invoice_line_ids
        self.assertEqual(len(inv_lines), 1)
        inv_line = inv_lines

        # Quantity = snapshot qty (rule-of-23 with no late entries → 21.0).
        self.assertAlmostEqual(inv_line.quantity, 21.0, places=2)
        self.assertAlmostEqual(inv_line.price_unit, 10.0, places=2)

        # Income account = contract line's product income account.
        expected_account = self.env["contract.contract"]._get_invoice_account(self.line)
        self.assertEqual(inv_line.account_id.id, expected_account)

        # Taxes derive from the product's sale taxes, company-scoped.
        expected_taxes = self.product.taxes_id.filtered(
            lambda t: not t.company_id or t.company_id == self.contract.company_id
        )
        self.assertTrue(expected_taxes, "Fixture product must carry sale taxes")
        # Un client sans position fiscale garde les taxes de l'article.
        self.assertFalse(move.fiscal_position_id)
        self.assertEqual(inv_line.tax_ids, expected_taxes)

    def test_customer_fiscal_position_maps_the_line_taxes(self):
        """Client en zone franche : sa position fiscale remplace la TVA de
        l'article par la taxe exonérée et son compte de produits par celui
        qu'elle désigne, comme une facture Odoo standard."""
        exempt_tax = self.tax_sale_a.copy({"name": "Exonéré zone franche", "amount": 0.0})
        income_account = self.env["account.account"].browse(
            self.env["contract.contract"]._get_invoice_account(self.line)
        )
        self.assertTrue(income_account, "Fixture product must carry an income account")
        free_zone_account = self.copy_account(income_account)
        free_zone = self.env["account.fiscal.position"].create(
            {
                "name": "Zone franche",
                "company_id": self.contract.company_id.id,
                "account_ids": [
                    Command.create(
                        {
                            "account_src_id": income_account.id,
                            "account_dest_id": free_zone_account.id,
                        }
                    )
                ],
            }
        )
        exempt_tax.write(
            {
                "fiscal_position_ids": [Command.set(free_zone.ids)],
                "original_tax_ids": [Command.set(self.tax_sale_a.ids)],
            }
        )
        self.owner.with_company(
            self.contract.company_id
        ).property_account_position_id = free_zone
        self._validate_and_confirm()

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

        self.assertEqual(move.fiscal_position_id, free_zone)
        self.assertEqual(move.invoice_line_ids.tax_ids, exempt_tax)
        self.assertEqual(move.invoice_line_ids.account_id, free_zone_account)
        self.assertEqual(move.amount_tax, 0.0)

    def test_income_account_falls_back_to_the_sale_journal(self):
        """Article et catégorie sans compte de produits : la ligne prend le
        compte par défaut du journal de vente, jamais un compte vide."""
        self.product.property_account_income_id = False
        self.product.categ_id.property_account_income_categ_id = False
        self._validate_and_confirm()

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

        self.assertTrue(move.journal_id.default_account_id)
        self.assertEqual(
            move.invoice_line_ids.account_id, move.journal_id.default_account_id
        )

    def test_storage_basis_is_frozen_onto_its_invoice_line(self):
        """L'assiette produite est rattachée à la facture qu'elle a servie.

        L'assiette est la pièce que le client peut contester six mois plus
        tard : elle doit rester lisible ligne à ligne (une palette, un motif)
        et rattachée à la ligne de facture qui l'a facturée. Le rattachement
        n'est posé qu'ICI, strictement après le succès réel de
        ``account.move.create()`` — voir
        ``contract.contract._wms_link_storage_basis_invoice_lines``.
        """
        self._validate_and_confirm()

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

        storage_line = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.contract_line_id == self.line
        )
        self.assertEqual(len(storage_line), 1)
        self.assertAlmostEqual(storage_line.quantity, 21.0, places=2)

        rows = self.env["wms.billing.stock.basis"].search(
            [
                ("contract_id", "=", self.contract.id),
                ("period_start", "=", self.period_start),
                ("period_end", "=", self.period_end),
            ]
        )
        self.assertEqual(len(rows), 21, "une ligne d'assiette par palette")
        self.assertEqual(rows.mapped("invoice_line_id"), storage_line)
        self.assertEqual(rows.mapped("invoice_id"), move)
        self.assertEqual(
            set(rows.mapped("reason")),
            {"receipt"},
            "les 21 palettes sont reçues pendant la période facturée",
        )
        self.assertTrue(
            all(rows.mapped("pallet_name")),
            "chaque ligne porte la référence de sa palette (INV-119)",
        )

    def test_invoiced_storage_basis_is_never_recomputed(self):
        """Une facture émise ne se réécrit pas : l'assiette gelée est finale.

        Une palette antidatée après coup — correction de saisie tardive,
        import rétroactif — ne doit pas pouvoir gonfler l'assiette d'une
        période déjà facturée. C'est la garantie qui rend l'assiette
        opposable ; sans elle, le montant facturé et sa justification
        divergeraient silencieusement.
        """
        self._validate_and_confirm()
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertAlmostEqual(move.invoice_line_ids.quantity, 21.0, places=2)

        self._wms_pallets(5)

        requantified = self.line._get_quantity_to_invoice(
            self.period_start, self.period_end, self.period_end
        )

        self.assertAlmostEqual(
            requantified,
            21.0,
            places=2,
            msg="l'assiette gelée est rendue telle quelle, jamais remesurée",
        )
        self.assertEqual(
            self.env["wms.billing.stock.basis"].search_count(
                [
                    ("contract_id", "=", self.contract.id),
                    ("period_start", "=", self.period_start),
                ]
            ),
            21,
        )

    def test_invoiced_storage_basis_keeps_a_pallet_returned_to_draft(self):
        """Une palette repassée en brouillon n'est plus facturable (décision
        du 9 octobre 2026), mais l'assiette d'une période facturée ne se
        remesure pas : ses lignes restent celles de la facture émise. Une
        assiette encore brouillon, elle, est remesurée sans cette palette.
        """
        self._validate_and_confirm()
        june_start = datetime.date(2026, 6, 1)
        june_end = datetime.date(2026, 6, 30)
        evidence_fields = [
            "pallet_id", "reason", "reception_datetime", "invoice_line_id"
        ]
        may_domain = [
            ("contract_id", "=", self.contract.id),
            ("period_start", "=", self.period_start),
        ]
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        invoiced = self.env["wms.billing.stock.basis"].search(may_domain)
        evidence = invoiced.read(evidence_fields)
        self.assertAlmostEqual(
            self.line._get_quantity_to_invoice(june_start, june_end, june_end),
            21.0,
            places=2,
        )

        invoiced[:1].pallet_id.state = "draft"

        self.assertAlmostEqual(
            self.line._get_quantity_to_invoice(
                self.period_start, self.period_end, self.period_end
            ),
            21.0,
            places=2,
            msg="l'assiette facturée est rendue telle quelle",
        )
        frozen = self.env["wms.billing.stock.basis"].search(may_domain)
        self.assertEqual(frozen.read(evidence_fields), evidence)
        self.assertAlmostEqual(move.invoice_line_ids.quantity, 21.0, places=2)
        self.assertAlmostEqual(
            self.line._get_quantity_to_invoice(june_start, june_end, june_end),
            20.0,
            places=2,
            msg="l'assiette brouillon de juin est remesurée sans la palette",
        )

    def test_contract_and_unlinked_move_wms_identity_cannot_be_forged(self):
        with self.assertRaises(UserError):
            self.env["contract.contract"].sudo().create(
                {
                    "name": "Forged validated contract",
                    "partner_id": self.owner.id,
                    "x_wms_validation_state": "validated",
                }
            )
        with self.assertRaises(UserError):
            self.contract.sudo().write({"x_wms_validation_state": "validated"})
        with self.assertRaises(UserError):
            self.env["account.move"].sudo().create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.owner.id,
                    "x_wms_contract_id": self.contract.id,
                    "x_wms_period_start": self.period_start,
                    "x_wms_period_end": self.period_end,
                }
            )
        ordinary_move = (
            self.env["account.move"]
            .sudo()
            .create({"move_type": "out_invoice", "partner_id": self.owner.id})
        )
        explicit_false_identity_move = (
            self.env["account.move"]
            .sudo()
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.owner.id,
                    "x_wms_contract_id": False,
                    "x_wms_period_start": False,
                    "x_wms_period_end": False,
                }
            )
        )
        self.assertFalse(explicit_false_identity_move.x_wms_contract_id)
        ordinary_move.write(
            {
                "x_wms_contract_id": False,
                "x_wms_period_start": False,
                "x_wms_period_end": False,
            }
        )
        with self.assertRaises(UserError):
            ordinary_move.write({"x_wms_contract_id": self.contract.id})

    def test_contract_period_unique_constraint_and_cancelled_replacement(self):
        self._validate_and_confirm()
        first = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        with self.assertRaises(ValidationError):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract, self.period_start, self.period_end
            )

        first.button_cancel()
        replacement = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertTrue(replacement)
        self.assertNotEqual(first, replacement)
        self.assertEqual(first.state, "cancel")
        self.assertEqual(
            replacement.x_wms_active_contract_period_key,
            "%s:%s:%s" % (self.contract.id, self.period_start, self.period_end),
        )

    def test_billing_lines_lists_leave_out_cancelled_invoices(self):
        """Un mois refacturé après annulation de sa facture ne compte qu'une
        fois dans le total par rubrique des « Lignes de facturation 3PL »."""
        self._validate_and_confirm()
        first = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        first.button_cancel()
        replacement = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        action = self.env.ref("wms_3pl_billing.action_wms_billing_invoice_lines")
        listed = self.env["account.move.line"].search(
            ast.literal_eval(action.domain)
            + [("move_id", "in", (first | replacement).ids)]
        )
        self.assertTrue(listed)
        self.assertEqual(listed.move_id, replacement)
        insurance = self.env.ref("wms_3pl_billing.action_wms_overrun_insurance_lines")
        self.assertIn(
            ("parent_state", "!=", "cancel"), ast.literal_eval(insurance.domain)
        )

    def test_internal_creation_rejects_partial_or_noncanonical_identity(self):
        self._validate_and_confirm()
        with self.assertRaisesRegex(UserError, "complete contract and period"):
            self.env["contract.contract"]._wms_create_billing_move(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.owner.id,
                    "x_wms_contract_id": self.contract.id,
                }
            )
        with self.assertRaisesRegex(UserError, "partner"):
            self.env["contract.contract"]._wms_create_billing_move(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.env["res.partner"]
                    .create({"name": "Wrong invoice owner"})
                    .id,
                    "company_id": self.contract.company_id.id,
                    "currency_id": self.contract.currency_id.id,
                    "journal_id": self.contract.journal_id.id,
                    "invoice_date": self.period_end,
                    "x_wms_contract_id": self.contract.id,
                    "x_wms_period_start": self.period_start,
                    "x_wms_period_end": self.period_end,
                }
            )

    def test_existing_exact_identity_move_is_validated_not_silently_accepted(self):
        self._validate_and_confirm()
        wrong_partner = self.env["res.partner"].create({"name": "Legacy wrong owner"})
        malformed = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        with_evidence_write_capability(malformed).write(
            {"partner_id": wrong_partner.id}
        )
        malformed = malformed.with_env(self.env)
        with self.assertRaisesRegex(UserError, "partner"):
            self.env["contract.contract"]._wms_validate_existing_billing_move(
                malformed, self.contract, self.period_start, self.period_end
            )

    def test_unlinked_wms_invoice_identity_determinants_are_immutable(self):
        self._validate_and_confirm()
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertFalse(move._wms_has_financial_evidence())
        attempts = {
            "x_wms_period_start": self.period_start + datetime.timedelta(days=1),
            "company_id": self.env.company.id,
            "partner_id": self.env["res.partner"].create({"name": "Other"}).id,
            "currency_id": self.env.ref("base.EUR").id,
            "journal_id": move.journal_id.id,
            "invoice_payment_term_id": False,
            "move_type": "entry",
            "invoice_date": self.period_start,
        }
        for field_name, value in attempts.items():
            with self.subTest(field=field_name), self.assertRaises(UserError):
                move.write({field_name: value})

    def test_cross_company_identity_is_rejected_before_period_uniqueness(self):
        self._validate_and_confirm()
        self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        other_data = self.setup_other_company(name="Wrong invoice company")
        self.env.user.company_ids = [Command.link(other_data["company"].id)]
        with self.assertRaisesRegex(UserError, "company"):
            self.env["contract.contract"]._wms_create_billing_move(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.owner.id,
                    "company_id": other_data["company"].id,
                    "currency_id": self.contract.currency_id.id,
                    "journal_id": other_data["default_journal_sale"].id,
                    "invoice_date": self.period_end,
                    "x_wms_contract_id": self.contract.id,
                    "x_wms_period_start": self.period_start,
                    "x_wms_period_end": self.period_end,
                }
            )

    def test_month_end_cron_creates_invoice(self):
        """action_wms_billing_month_end reaches account.move.create without crashing.

        Drives the cron entry point against a current-month period so the
        contract is picked up; asserts a draft invoice now exists for the owner
        (previously invoices_created=0 due to the AttributeError).
        """
        self._validate_and_confirm()

        # Re-home the snapshot/line onto the current month so the cron's
        # month-end period selects them.
        today = datetime.date.today()
        period_start = today.replace(day=1)

        self._create_done_picking(
            self.env.company,
            self.owner,
            21.0,
            datetime.datetime.combine(period_start, datetime.time(12)),
            picking_code="incoming",
            product=self.product,
        )

        before = self.env["account.move"].search_count(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        self.env["contract.contract"].action_wms_billing_month_end()
        after = self.env["account.move"].search_count(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        self.assertGreater(
            after,
            before,
            "Month-end cron created no invoice for the validated contract",
        )

    def test_invoice_generation_no_product_taxes(self):
        """Edge: product with NO sale taxes → invoice still created, empty taxes.

        Mis-derivation or a hard tax requirement would raise; the line must come
        out untaxed with no error.
        """
        self._validate_and_confirm()

        notax_product = self.env["product.product"].create(
            {
                "name": "Untaxed Storage Service",
                "type": "service",
                "uom_id": self.env.ref("uom.product_uom_unit").id,
                "taxes_id": [Command.clear()],
                "property_account_income_id": self.company_data[
                    "default_account_revenue"
                ].id,
                **_wms_category_vals(self.env),
            }
        )
        self.line.product_id = notax_product

        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )

        self.assertTrue(move, "Invoice must still be created for an untaxed product")
        self.assertEqual(len(move.invoice_line_ids), 1)
        self.assertFalse(
            move.invoice_line_ids.tax_ids,
            "Untaxed product must yield an empty tax set",
        )

    def test_cross_company_invoice_values_and_environment_follow_contract(self):
        accounting = self._cross_company_accounting()
        other_company, revenue_account, receivable_account, journal, sale_tax = (
            accounting
        )
        self.env.user.company_ids = [Command.link(other_company.id)]
        # Un contrat de facturation est dans la devise de sa société : celle
        # de l'autre société, pas celle de la société de l'utilisateur.
        contract_currency = other_company.currency_id
        owner = self.env["res.partner"].create({"name": "TASK-057 EUR Owner"})
        owner.with_company(
            other_company
        ).property_account_receivable_id = receivable_account
        contract, handling_line = self._cross_company_contract(
            other_company, owner, journal, contract_currency, revenue_account, sale_tax
        )
        self._seed_cross_company_evidence(other_company, owner)
        contract.action_wms_validate()
        self.assertEqual(contract.currency_id, contract_currency)
        move = self.env["contract.contract"]._generate_invoice_draft(
            contract, self.period_start, self.period_end
        )
        self.assertTrue(move)
        self._assert_cross_company_invoice(
            move,
            other_company,
            contract_currency,
            journal,
            revenue_account,
            sale_tax,
            handling_line,
        )

    # ── Devise : les tarifs sont des montants dans la devise de la société ─

    def _foreign_currency(self):
        """Une devise active autre que celle de la société du contrat."""
        company_currency = self.contract.company_id.currency_id
        foreign = self.env.ref("base.EUR")
        if foreign == company_currency:
            foreign = self.env.ref("base.CHF")
        foreign.active = True
        return foreign

    def test_billing_contract_in_another_currency_is_refused(self):
        foreign = self._foreign_currency()
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            self.contract.currency_id = foreign
        journal = self.env["account.journal"].create(
            {
                "name": "Foreign Sales",
                "code": "FXS",
                "type": "sale",
                "company_id": self.contract.company_id.id,
                "currency_id": foreign.id,
            }
        )
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            self.contract.journal_id = journal
        self.assertEqual(self.contract.currency_id, self.contract.company_id.currency_id)

    def test_contract_in_another_currency_cannot_become_a_billing_contract(self):
        """Un contrat hors facturation 3PL garde sa devise ; une ligne ``wms_*``
        en fait un contrat de facturation, refusé dans une autre devise."""
        foreign = self._foreign_currency()
        plain = self.env["contract.contract"].create(
            {
                "name": "Plain foreign contract",
                "partner_id": self.env["res.partner"].create({"name": "Foreign"}).id,
                "company_id": self.env.company.id,
                "currency_id": foreign.id,
            }
        )
        self.assertEqual(plain.currency_id, foreign)
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            self.env["contract.line"].create(
                {
                    "contract_id": plain.id,
                    "product_id": self.product.id,
                    "name": "Handling",
                    "qty_type": "wms_handling",
                    "price_unit": 1.0,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": self.period_start,
                }
            )

    def test_tariff_on_a_contract_in_another_currency_is_refused(self):
        """Un tarif fait de son contrat un contrat de facturation : créé ou
        réaffecté sur un contrat d'une autre devise, il est refusé."""
        foreign = self._foreign_currency()
        Contract = self.env["contract.contract"]
        foreign_contract = Contract.create(
            {
                "name": "Foreign plain",
                "partner_id": self.env["res.partner"].create({"name": "Fx"}).id,
                "company_id": self.env.company.id,
                "currency_id": foreign.id,
            }
        )
        home_contract = Contract.create(
            {
                "name": "Home plain",
                "partner_id": self.env["res.partner"].create({"name": "Home"}).id,
                "company_id": self.env.company.id,
            }
        )
        tariff = {"tariff_model": "storage", "rate_storage": 10.0}
        Tariff = self.env["wms.tariff.config"]
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            Tariff.create({"contract_id": foreign_contract.id, **tariff})
        moved = Tariff.create({"contract_id": home_contract.id, **tariff})
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            moved.contract_id = foreign_contract
        self.assertEqual(moved.contract_id, home_contract)

    def test_contract_saved_in_another_currency_is_not_invoiced_in_it(self):
        """Un contrat enregistré dans une autre devise avant la règle n'est
        jamais facturé dans cette devise : ses tarifs sont en devise société."""
        foreign = self._foreign_currency()
        self.env.cr.execute(
            "UPDATE contract_contract SET manual_currency_id = %s WHERE id = %s",
            (foreign.id, self.contract.id),
        )
        self.contract.invalidate_recordset(["manual_currency_id", "currency_id"])
        self.assertEqual(self.contract.currency_id, foreign)
        self._validate_and_confirm()
        with self.assertRaisesRegex(UserError, "the currency of its company"):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract, self.period_start, self.period_end
            )

    def test_draft_left_in_another_currency_is_neither_approved_nor_posted(self):
        """Un brouillon 3PL resté dans une autre devise (d'avant la règle)
        n'est ni validé, ni confirmé, ni comptabilisé."""
        self._validate_and_confirm()
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        foreign = self._foreign_currency()
        self.env.cr.execute(
            "UPDATE account_move SET currency_id = %s WHERE id = %s",
            (foreign.id, move.id),
        )
        move.invalidate_recordset(["currency_id"])
        self.assertEqual(move.currency_id, foreign)
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            move.action_wms_invoice_validate()
        self.assertEqual(move.x_wms_validation_state, "draft")
        self.env.cr.execute(
            "UPDATE account_move SET x_wms_validation_state = 'validated' WHERE id = %s",
            (move.id,),
        )
        move.invalidate_recordset(["x_wms_validation_state"])
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            move.action_wms_invoice_confirm()
        self.assertEqual(move.state, "draft")
        self.env.cr.execute(
            "UPDATE account_move SET x_wms_validation_state = 'invoiced' WHERE id = %s",
            (move.id,),
        )
        move.invalidate_recordset(["x_wms_validation_state"])
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            move.action_post()
        self.assertEqual(move.state, "draft")

    def test_oca_draft_with_a_wms_line_in_another_currency_is_not_approved(self):
        """Une facture du contrat produite par l'OCA, sans identité 3PL mais
        avec une ligne ``wms_*``, est une facture 3PL : dans une autre devise,
        elle n'est pas validée."""
        foreign = self._foreign_currency()
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.owner.id,
                "currency_id": foreign.id,
                "invoice_line_ids": [
                    Command.create(
                        {"product_id": self.product.id, "quantity": 1.0, "price_unit": 10.0}
                    )
                ],
            }
        )
        self.env.cr.execute(
            "UPDATE account_move_line SET contract_line_id = %s WHERE move_id = %s"
            " AND display_type = 'product'",
            (self.line.id, move.id),
        )
        move.invalidate_recordset()
        move.invoice_line_ids.invalidate_recordset(["contract_line_id"])
        self.assertFalse(move.x_wms_contract_id)
        self.assertEqual(move.invoice_line_ids.contract_line_id, self.line)
        with self.assertRaisesRegex(ValidationError, "the currency of its company"):
            move.action_wms_invoice_validate()

    def test_invoice_is_in_the_company_currency(self):
        self._validate_and_confirm()
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, self.period_start, self.period_end
        )
        self.assertEqual(move.currency_id, self.contract.company_id.currency_id)

    def test_month_end_creates_fresh_company_scoped_snapshots_and_invoices(self):
        data = self._setup_two_company_month_end_storage(3.0, 7.0)

        self.env["contract.contract"].action_wms_billing_month_end()

        snapshots = self.env["wms.stock.snapshot"].search(
            [
                ("date", "=", data["period_end"]),
                ("owner_id", "=", data["owner"].id),
                ("product_id", "=", self.product.id),
                ("snapshot_type", "=", "monthly"),
            ]
        )
        current_snapshot = snapshots.filtered(
            lambda snapshot: snapshot.company_id == self.env.company
        )
        other_snapshot = snapshots.filtered(
            lambda snapshot: snapshot.company_id == data["other_company"]
        )
        current_move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", data["current_contract"].id)]
        )
        other_move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", data["other_contract"].id)]
        )
        self.assertEqual(current_snapshot.qty, 3.0)
        self.assertEqual(other_snapshot.qty, 7.0)
        self.assertEqual(current_move.invoice_line_ids.quantity, 3.0)
        self.assertEqual(other_move.invoice_line_ids.quantity, 7.0)
        self.assertEqual(current_move.company_id, self.env.company)
        self.assertEqual(other_move.company_id, data["other_company"])

    def _current_company_snapshot_ids(self, data):
        return (
            self.env["wms.stock.snapshot"]
            .search(
                [
                    ("date", "=", data["period_end"]),
                    ("company_id", "=", self.env.company.id),
                ]
            )
            .ids
        )

    def test_stale_storage_snapshot_fails_closed_and_other_company_continues(self):
        data = self._setup_two_company_month_end_storage(5.0, 7.0)
        current_warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        stale = with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
            {
                "date": data["period_end"],
                "owner_id": data["owner"].id,
                "location_id": current_warehouse.lot_stock_id.id,
                "product_id": self.product.id,
                "qty": 999.0,
                "snapshot_type": "monthly",
                "company_id": self.env.company.id,
            }
        )
        before_snapshot_ids = self._current_company_snapshot_ids(data)

        result = self.env["contract.contract"].action_wms_billing_month_end()

        failed_moves = self.env["account.move"].search(
            [("x_wms_contract_id", "=", data["current_contract"].id)]
        )
        valid_move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", data["other_contract"].id)]
        )
        after_snapshot_ids = self._current_company_snapshot_ids(data)
        self.assertFalse(failed_moves)
        self.assertTrue(valid_move)
        self.assertEqual(valid_move.invoice_line_ids.quantity, 7.0)
        self.assertEqual(before_snapshot_ids, after_snapshot_ids)
        self.assertEqual(stale.qty, 999.0)
        self.assertGreaterEqual(result["error_count"], 1)

    def test_snapshot_orm_failure_rolls_back_partial_work_and_batch_continues(self):
        data = self._setup_two_company_month_end_storage(5.0, 7.0)
        snapshot = self.env["wms.stock.snapshot"]
        hooks = self._snapshot_failure_hooks(snapshot, data)
        model_class, original_compute, partial_ids, failing_compute, tracking_create = (
            hooks
        )
        current_snapshots = snapshot.with_company(self.env.company)
        self.assertTrue(original_compute(current_snapshots, data["period_end"]))
        snapshot_domain = [
            ("date", "=", data["period_end"]),
            ("company_id", "=", self.env.company.id),
        ]

        with (
            patch.object(model_class, "_compute_qty_at_date", failing_compute),
            patch.object(model_class, "create", tracking_create),
        ):
            with self.assertRaises(IntegrityError):
                with self.env.cr.savepoint():
                    current_snapshots._create_snapshot(data["period_end"])
            self.assertTrue(partial_ids)
            self.assertFalse(snapshot.browse(partial_ids).exists())
            self.assertFalse(snapshot.search(snapshot_domain))
            partial_ids.clear()
            result = self.env["contract.contract"].action_wms_billing_month_end()
            self.assertTrue(partial_ids)
        self.assertFalse(snapshot.search(snapshot_domain))
        self.assertFalse(snapshot.browse(partial_ids).exists())
        self._assert_failed_company_has_no_invoice_evidence(snapshot, data)
        self.assertGreaterEqual(result["error_count"], 1)

    # ── Règle fin de mois : une ligne par tarif, au centime ───────────────

    def _late_rule_contract(self, standard, late):
        """Contrat 45 / 35 sous la règle des 7 derniers jours (seuil du 25 mai) :
        ``standard`` palettes reçues le 1er, ``late`` le 28. Le rapport 35/45
        n'a pas d'écriture décimale finie."""
        owner = self.env["res.partner"].create({"name": "QA Late Rule Exact"})
        contract = self.env["contract.contract"].create(
            {
                "name": "QA Late Rule Exact",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 45.0,
                "rate_storage_late": 35.0,
                "late_rule": "last_7_days",
            }
        ).action_validate()
        line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.product.id,
                "name": "QA late storage",
                "qty_type": "wms_storage",
                "price_unit": 45.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": self.period_start,
            }
        )
        contract.action_wms_validate()
        self._wms_pallets(standard, owner=owner)
        self._wms_pallets(
            late, owner=owner, received_on=datetime.datetime(2026, 5, 28, 9)
        )
        return contract, line

    def _storage_lines(self, move, contract_line):
        lines = move.invoice_line_ids.filtered(
            lambda inv_line: inv_line.contract_line_id == contract_line
        )
        standard = lines.filtered(lambda inv_line: inv_line.price_unit == 45.0)
        late = lines.filtered(lambda inv_line: inv_line.price_unit == 35.0)
        self.assertEqual(lines, standard | late, "une ligne par tarif, rien d'autre")
        return standard, late

    def test_late_rule_storage_bills_each_rate_exactly(self):
        """Trois palettes au tarif standard, une au tarif réduit : 3 × 45 + 35
        = 170,00, jamais une « quantité équivalente » 3,78 × 45 = 170,10.

        Chaque ligne dit un nombre entier de palettes et son tarif, avec le
        compte et les taxes de la ligne d'entreposage ; chaque palette de
        l'assiette est gelée sur la ligne qui la facture."""
        contract, line = self._late_rule_contract(3, 1)

        move = self.env["contract.contract"]._generate_invoice_draft(
            contract, self.period_start, self.period_end
        )

        standard, late = self._storage_lines(move, line)
        self.assertEqual((standard.quantity, late.quantity), (3.0, 1.0))
        self.assertEqual(
            move.currency_id.compare_amounts(move.amount_untaxed, 3 * 45.0 + 35.0), 0
        )
        self.assertEqual(late.account_id, standard.account_id)
        self.assertEqual(late.tax_ids, standard.tax_ids)
        self.assertEqual(standard.name, "QA late storage")
        self.assertNotEqual(late.name, standard.name)
        rows = self.env["wms.billing.stock.basis"].search(
            [("contract_id", "=", contract.id)]
        )
        late_rows = rows.filtered(lambda row: row.reception_datetime.day == 28)
        self.assertEqual(len(late_rows), 1)
        self.assertEqual(late_rows.invoice_line_id, late)
        self.assertEqual((rows - late_rows).invoice_line_id, standard)

    def test_late_rule_day_follows_company_business_timezone(self):
        """Le jour d'une réception, pour la Règle fin de mois, est le jour
        métier de la société, comme les bornes du mois facturé : à Lagos
        (UTC+1), une palette reçue à 00:30 le jour du seuil (23:30 UTC la
        veille) est tardive comme celle reçue à midi ; la veille du seuil,
        00:30 et midi restent au tarif standard."""
        self.env.company.partner_id.tz = "Africa/Lagos"
        contract, line = self._late_rule_contract(0, 0)
        # Seuil des 7 derniers jours de mai : le 25. Heures locales en UTC naïf.
        threshold_day = [
            datetime.datetime(2026, 5, 24, 23, 30),  # 25 mai, 00:30 à Lagos
            datetime.datetime(2026, 5, 25, 11, 0),  # 25 mai, 12:00 à Lagos
        ]
        day_before = [
            datetime.datetime(2026, 5, 23, 23, 30),  # 24 mai, 00:30 à Lagos
            datetime.datetime(2026, 5, 24, 11, 0),  # 24 mai, 12:00 à Lagos
        ]
        for received_on in threshold_day + day_before:
            self._wms_pallets(1, owner=contract.partner_id, received_on=received_on)

        move = self.env["contract.contract"]._generate_invoice_draft(
            contract, self.period_start, self.period_end
        )

        standard, late = self._storage_lines(move, line)
        rows = self.env["wms.billing.stock.basis"].search(
            [("contract_id", "=", contract.id)]
        )
        self.assertEqual(
            sorted(
                rows.filtered(lambda row: row.invoice_line_id == late).mapped(
                    "reception_datetime"
                )
            ),
            threshold_day,
        )
        self.assertEqual(
            sorted(
                rows.filtered(lambda row: row.invoice_line_id == standard).mapped(
                    "reception_datetime"
                )
            ),
            day_before,
        )
        self.assertEqual(
            move.currency_id.compare_amounts(move.amount_untaxed, 2 * 45.0 + 2 * 35.0),
            0,
        )

    def test_late_rule_storage_cancel_and_credit_keep_exact_lines(self):
        """Annulée, la facture se refait à l'identique, l'assiette gelée sur
        les nouvelles lignes ; émise puis créditée, son avoir rend les deux
        lignes, au centime."""
        contract, line = self._late_rule_contract(3, 1)
        Contract = self.env["contract.contract"]
        first = Contract._generate_invoice_draft(
            contract, self.period_start, self.period_end
        )
        first.button_cancel()

        move = Contract._generate_invoice_draft(
            contract, self.period_start, self.period_end
        )

        self.assertNotEqual(move, first)
        standard, late = self._storage_lines(move, line)
        self.assertEqual((standard.quantity, late.quantity), (3.0, 1.0))
        rows = self.env["wms.billing.stock.basis"].search(
            [("contract_id", "=", contract.id)]
        )
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows.invoice_line_id, standard | late)

        move.action_wms_invoice_validate()
        move.action_wms_invoice_confirm()
        refund = move._reverse_moves()
        self.assertEqual(
            sorted(zip(refund.invoice_line_ids.mapped("quantity"),
                       refund.invoice_line_ids.mapped("price_unit"))),
            [(1.0, 35.0), (3.0, 45.0)],
        )
        self.assertEqual(
            move.currency_id.compare_amounts(refund.amount_untaxed, 170.0), 0
        )


@tagged("post_install", "-at_install")
class TestWmsMonthEndNotification(TestWmsInvoiceGenerationBase):
    """Fin de mois : « Notification responsable logistique — Email automatique ».

    Avant cette série, le traitement de fin de mois s'arrêtait à l'étape 6 : les
    brouillons étaient écrits, et personne n'était prévenu qu'il fallait les
    vérifier avant que la Direction générale ne les valide.
    """

    def setUp(self):
        super().setUp()
        self.Contract = self.env["contract.contract"]
        self.Params = self.env["ir.config_parameter"].sudo()
        self.Mail = self.env["mail.mail"]

    def _month_end_mails(self):
        return self.Mail.search(
            [("model", "=", "res.company"), ("res_id", "=", self.env.company.id)]
        )

    def _run_month_end_with_one_invoice(self):
        self._validate_and_confirm()
        today = datetime.date.today()
        period_start = today.replace(day=1)
        self._create_done_picking(
            self.env.company,
            self.owner,
            21.0,
            datetime.datetime.combine(period_start, datetime.time(12)),
            picking_code="incoming",
            product=self.product,
        )
        return self.Contract.action_wms_billing_month_end()

    # ── L'envoi ──────────────────────────────────────────────────────────

    def test_month_end_notifies_once_for_the_whole_run(self):
        """Quinze clients font quinze factures, pas quinze courriels."""
        responsable = self.env["res.partner"].create(
            {"name": "Responsable logistique", "email": "resp@example.com"}
        )
        self.Params.set_str(
            self.Contract.MONTH_END_RECIPIENTS_PARAM, str(responsable.id)
        )
        before = len(self._month_end_mails())

        result = self._run_month_end_with_one_invoice()

        self.assertGreaterEqual(result["created_count"], 1)
        self.assertEqual(result["notified"], 1)
        mails = self._month_end_mails()
        self.assertEqual(len(mails) - before, 1)
        self.assertIn(responsable, mails[-1].recipient_ids)

    def test_notification_lists_the_drafts_to_check(self):
        self._run_month_end_with_one_invoice()

        body = self._month_end_mails()[-1].body_html

        self.assertIn(self.owner.name, body)
        self.assertIn("Fin de mois", self._month_end_mails()[-1].subject)
        self.assertIn("facture(s) brouillon", self._month_end_mails()[-1].subject)

    def test_nothing_created_and_nothing_failed_means_nothing_sent(self):
        """Rien à facturer, rien en échec : il n'y a rien à dire."""
        before = len(self._month_end_mails())

        notified = self.Contract._wms_notify_month_end(
            self.env["account.move"],
            datetime.date(2026, 9, 1),
            datetime.date(2026, 9, 30),
            error_count=0,
        )

        self.assertEqual(notified, 0)
        self.assertEqual(len(self._month_end_mails()), before)

    def test_a_month_that_produces_nothing_still_warns(self):
        """Un mois sans facture est le cas où prévenir compte le plus.

        Sans ce courriel, un mois entier peut passer sans facturer un seul
        client, et la seule trace serait une ligne de journal serveur.
        """
        before = len(self._month_end_mails())

        notified = self.Contract._wms_notify_month_end(
            self.env["account.move"],
            datetime.date(2026, 9, 1),
            datetime.date(2026, 9, 30),
            error_count=3,
        )

        self.assertEqual(notified, 1)
        mails = self._month_end_mails()
        self.assertEqual(len(mails) - before, 1)
        self.assertIn("en échec", mails[-1].subject)
        self.assertIn("ne seront pas facturés", mails[-1].body_html)

    def _run_post_migrate_3_9(self):
        path = pathlib.Path(__file__).parents[1] / "migrations/20.0.3.9.0/post-migrate.py"
        spec = importlib.util.spec_from_file_location("wms_3pl_billing_pm_3_9", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        script.migrate(self.env.cr, "20.0.3.8.0")

    def test_post_migrate_3_9_names_failed_contracts_on_an_old_body(self):
        """Une base d'avant 20.0.3.9.0 garde son corps noupdate, qui renvoie au
        journal du serveur, dans le texte livré comme dans une traduction faite
        à la main : dans chaque langue, la migration remplace le paragraphe
        d'erreur, repéré par sa condition, et place le tableau des contrats en
        échec avant celui des factures ; rejouée, elle ne change plus rien. Une
        simple mention de la clé, sans le tableau, ne l'arrête pas. Le corps
        migré nomme chaque contrat en échec."""
        template = self.env.ref("wms_3pl_billing.mail_template_month_end_review")
        invoices = (
            "<table t-if=\"ctx.get('wms_invoice_rows')\"><tr><td>x</td></tr></table>"
        )
        old = {
            # Traduction anglaise faite à la main sur la base.
            "en_US": "<div><p t-if=\"ctx.get('wms_error_count')\" "
            "style=\"color: #b03030;\"><strong "
            "t-out=\"ctx.get('wms_error_count')\"/> contract(s) produced no "
            "invoice. The server log names each contract and its cause.</p>"
            f"{invoices}</div>",
            # Texte livré avant 20.0.3.9.0.
            "fr_FR": "<div><!-- retouche : ctx['wms_error_rows'] à afficher -->"
            "<p t-if=\"ctx.get('wms_error_count')\" style=\"color: #b03030;\">"
            "\n        <strong t-out=\"ctx.get('wms_error_count')\"/> contrat(s) "
            "n'ont produit aucune facture :\n        le traitement s'est arrêté "
            "sur eux. Le journal du serveur nomme chaque contrat et sa\n        "
            "cause. Tant qu'elle n'est pas levée, ces clients ne seront pas "
            f"facturés pour la période.\n    </p>{invoices}</div>",
        }
        self.env.cr.execute(
            "UPDATE mail_template SET body_html = %s WHERE id = %s",
            (Json(old), template.id),
        )

        self._run_post_migrate_3_9()
        self.env.cr.execute(
            "SELECT body_html FROM mail_template WHERE id = %s", (template.id,)
        )
        migrated = self.env.cr.fetchone()[0]
        self._run_post_migrate_3_9()
        self.env.cr.execute(
            "SELECT body_html FROM mail_template WHERE id = %s", (template.id,)
        )
        self.assertEqual(self.env.cr.fetchone()[0], migrated, "a rerun changes nothing")

        failed_table = "<table t-if=\"ctx.get('wms_error_rows')\""
        for lang in ("en_US", "fr_FR"):
            body = migrated[lang]
            self.assertNotIn("journal du serveur", body, lang)
            self.assertNotIn("server log", body, lang)
            self.assertIn(
                "Tant que leur cause n'est pas levée, ces clients ne seront pas "
                "facturés",
                body,
                lang,
            )
            self.assertEqual(body.count("wms_error_count')\" style"), 1, lang)
            self.assertEqual(body.count(failed_table), 1, lang)
            self.assertLess(body.index(failed_table), body.index("wms_invoice_rows"))

        template.invalidate_recordset(["body_html"])
        self.Contract._wms_notify_month_end(
            self.env["account.move"],
            datetime.date(2026, 9, 1),
            datetime.date(2026, 9, 30),
            error_count=1,
            failures=[
                {
                    "contract": "QA migrated contract",
                    "client": "QA migrated client",
                    "month": "September 2026",
                    "cause": "QA migrated cause",
                }
            ],
        )
        sent = self._month_end_mails()[-1].body_html
        for text in (
            "QA migrated contract",
            "QA migrated client",
            "September 2026",
            "QA migrated cause",
        ):
            self.assertIn(text, sent)

    def test_a_deleted_template_does_not_lose_the_invoices(self):
        """La facturation est déjà écrite : un modèle manquant ne l'annule pas."""
        self.env.ref("wms_3pl_billing.mail_template_month_end_review").unlink()

        result = self._run_month_end_with_one_invoice()

        self.assertGreaterEqual(result["created_count"], 1)
        self.assertEqual(result["notified"], 0)

    # ── Les destinataires ────────────────────────────────────────────────

    def test_recipients_read_from_parameter_first(self):
        chosen = self.env["res.partner"].create({"name": "Destinataire réglé"})
        self.Params.set_str(
            self.Contract.MONTH_END_RECIPIENTS_PARAM, str(chosen.id)
        )
        self.assertEqual(self.Contract._wms_month_end_recipients(), chosen)

    def test_recipients_fall_back_to_the_logistics_manager_group(self):
        """La notification vise un rôle, pas une personne."""
        self.Params.set_str(self.Contract.MONTH_END_RECIPIENTS_PARAM, "")
        group = self.env.ref("wms_security.group_responsable_logistique")
        member = self.env["res.users"].create(
            {
                "name": "Responsable du mois",
                "login": "resp_logistique_mois",
                "email": "resp.mois@example.com",
                "group_ids": [(4, group.id)],
            }
        )

        recipients = self.Contract._wms_month_end_recipients()

        self.assertIn(member.partner_id, recipients)

    def test_recipients_never_resolve_to_nobody(self):
        """Une facture brouillon que personne ne vérifie part fausse."""
        self.Params.set_str(self.Contract.MONTH_END_RECIPIENTS_PARAM, "")
        group = self.env.ref("wms_security.group_responsable_logistique")
        self.env["res.users"].search(
            [("all_group_ids", "in", group.id)]
        ).write({"group_ids": [(3, group.id)]})

        recipients = self.Contract._wms_month_end_recipients()

        self.assertTrue(recipients)
