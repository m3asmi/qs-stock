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

import datetime
from unittest.mock import patch


from odoo import Command

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.product.models.product_template import ProductTemplate

from odoo.addons.wms_stock_snapshot.models.wms_stock_snapshot import (
    with_snapshot_creation_capability,
)

from .common_received_pallets import create_received_pallets
from .scan_mark import screen_scan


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


class TestWmsInvoiceGenerationBase(AccountTestInvoicingCommon):
    """Shared month-end invoice fixture and focused construction helpers."""

    @classmethod
    def _setup_storage_contract(cls):
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "QA 3PL Contract",
                "partner_id": cls.owner.id,
                "company_id": cls.env.company.id,
            }
        )
        cls.env["wms.tariff.config"].create(
            {
                "contract_id": cls.contract.id,
                "tariff_model": "storage",
                "rate_storage": 10.0,
                "rate_storage_late": 5.0,
                "late_rule": "fixed_day_23",
                "late_rule_fixed_day": 23,
            }
        ).action_validate()
        cls.line = cls.env["contract.line"].create(
            {
                "contract_id": cls.contract.id,
                "product_id": cls.product.id,
                "name": "Storage May 2026",
                "qty_type": "wms_storage",
                "quantity": 1.0,
                "price_unit": 10.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": cls.period_start,
            }
        )

    @classmethod
    def _wms_pallets(
        cls, count, owner=None, company=None, received_on=None, product=None
    ):
        """``count`` palettes réelles du client, pour l'assiette du Stock facturable.

        Depuis le correctif de l'assiette (option D de
        ``docs/analysis/2026-09-07_base_stock_facturable_ecart_S5.md``),
        l'entreposage se facture depuis ``wms.billing.stock.basis``, mesurée
        sur les ``wms.pallet`` du client — plus depuis ``wms.stock.snapshot``,
        qui reste un relevé d'inventaire physique. Une fixture d'entreposage
        doit donc fournir des palettes, et la règle les compte à l'unité
        (INV-119) : ``count`` palettes valent ``count``.

        ``received_on`` par défaut au 1er jour de la période facturée, soit
        loin de la fenêtre de la Règle fin de mois — les montants attendus des
        tests d'origine sont donc préservés au centime. Palettes reçues
        (rangées) : une palette en brouillon ne se facture pas.
        """
        count = int(count)
        if not count:
            return cls.env["wms.pallet"]
        company = company or cls.env.company
        received_on = received_on or datetime.datetime.combine(
            cls.period_start, datetime.time(9)
        )
        dimension = cls.env.ref("wms_pallet.pallet_dimension_euro")
        return create_received_pallets(
            cls.env["wms.pallet"].with_company(company),
            [
                {
                    "owner_id": (owner or cls.owner).id,
                    "product_id": (product or cls.product).id,
                    "carton_qty": 1,
                    "dimension_id": dimension.id,
                    "reception_datetime": received_on,
                    "company_id": company.id,
                }
                for _ in range(count)
            ],
        )

    @classmethod
    def _setup_month_end_snapshot(cls):
        """Les deux artefacts du mois, désormais distincts.

        ``wms.stock.snapshot`` : relevé d'inventaire physique, inchangé — il
        reste vérifié par ``_wms_generate_and_validate_company_snapshot`` et
        alimente encore le repli forfaitaire historique.

        21 ``wms.pallet`` : l'assiette du Stock facturable, celle que l'entreposage facture
        depuis le correctif. Les 21 palettes portent exactement le nombre que
        la ligne de relevé portait, pour que tous les montants attendus des
        tests existants restent identiques au centime.
        """
        cls.internal_loc = cls.env["stock.location"].search(
            [("usage", "=", "internal"), ("company_id", "=", cls.env.company.id)],
            limit=1,
        )
        with_snapshot_creation_capability(cls.env["wms.stock.snapshot"]).create(
            {
                "date": cls.period_end,
                "owner_id": cls.owner.id,
                "location_id": cls.internal_loc.id,
                "product_id": cls.product.id,
                "qty": 21.0,
                "snapshot_type": "monthly",
                "company_id": cls.env.company.id,
            }
        )
        cls._wms_pallets(21)

    @classmethod
    def setUpClass(cls):
        with patch.object(
            ProductTemplate,
            "create",
            _backfill_category_on_create(ProductTemplate.create),
        ):
            super().setUpClass()

        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.owner = cls.env["res.partner"].create(
            {"name": "QA 3PL Owner"}
        )
        cls.product = cls.product_a
        cls.period_start = datetime.date(2026, 5, 1)
        cls.period_end = datetime.date(2026, 5, 31)
        cls._setup_storage_contract()
        cls._setup_month_end_snapshot()

    def _warehouse_and_picking_type(self, company, picking_code):
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        )
        if not warehouse:
            warehouse = self.env["stock.warehouse"].create(
                {
                    "name": "%s Warehouse" % company.name,
                    "code": "C%s" % company.id,
                    "company_id": company.id,
                }
            )
        picking_type = self.env["stock.picking.type"].search(
            [("warehouse_id", "=", warehouse.id), ("code", "=", picking_code)],
            limit=1,
        )
        return warehouse, picking_type

    def _picking_locations(self, warehouse, picking_code):
        if picking_code == "incoming":
            return self.env.ref(
                "stock.stock_location_suppliers"
            ), warehouse.lot_stock_id
        return warehouse.lot_stock_id, self.env.ref("stock.stock_location_customers")

    def _handled_pallets(self, count, owner, company, product):
        """``count`` palettes annoncées, chacune dans son colis, pour la manutention.

        La manutention se facture à la palette (décision du 11 octobre 2026) :
        une ligne d'opération sans palette est une preuve manquante. Laissées
        en brouillon et sans date de réception, ces palettes n'entrent pas dans
        l'assiette de l'entreposage.
        """
        packages = self.env["stock.package"].create([{} for _ in range(count)])
        return self.env["wms.pallet"].with_company(company).create(
            [
                {
                    "owner_id": owner.id,
                    "product_id": product.id,
                    "carton_qty": 1,
                    "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                    "package_id": package.id,
                    "company_id": company.id,
                }
                for package in packages
            ]
        )

    def _set_picking_done_quantity(
        self, move, picking, product, quantity, pallets=None
    ):
        values = {"quantity": quantity, "owner_id": picking.partner_id.id}
        if pallets:
            # Une ligne par palette : celle que la réception remplit, celle
            # dont la sortie prélève.
            move.move_line_ids.unlink()
            package_field = (
                "result_package_id"
                if picking.picking_type_code == "incoming"
                else "package_id"
            )
            self.env["stock.move.line"].with_company(picking.company_id).create(
                [
                    {
                        "move_id": move.id,
                        "picking_id": picking.id,
                        "product_id": product.id,
                        "uom_id": product.uom_id.id,
                        "location_id": picking.location_id.id,
                        "location_dest_id": picking.location_dest_id.id,
                        **values,
                        "quantity": quantity / len(pallets),
                        package_field: pallet.package_id.id,
                    }
                    for pallet in pallets
                ]
            )
            return
        if move.move_line_ids:
            move.move_line_ids.write(values)
            return
        self.env["stock.move.line"].with_company(picking.company_id).create(
            {
                "move_id": move.id,
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
                **values,
            }
        )

    # pylint: disable-next=missing-return  # a fixture: no caller reads a result
    def _validate_fixture_picking(self, picking):
        protected = picking.with_context(skip_backorder=True)
        control_class = next(
            (
                model_class
                for model_class in type(protected).__mro__
                if model_class.__module__.startswith(
                    "odoo.addons.wms_reception_control."
                )
            ),
            None,
        )
        if control_class:
            super(control_class, protected).button_validate()
        else:
            protected.button_validate()

    def _create_done_picking(
        self,
        company,
        owner,
        quantity,
        done_at,
        picking_code="outgoing",
        product=None,
        pallet_count=0,
    ):
        """Une opération faite ; ``pallet_count`` palettes portent sa quantité."""
        product = product or self.product
        warehouse, picking_type = self._warehouse_and_picking_type(
            company, picking_code
        )
        source_location, destination_location = self._picking_locations(
            warehouse, picking_code
        )
        picking_vals = {
            "partner_id": owner.id,
            "picking_type_id": picking_type.id,
            "location_id": source_location.id,
            "location_dest_id": destination_location.id,
            "company_id": company.id,
        }
        if (
            picking_code == "incoming"
            and "wms_valeur_declaree" in self.env["stock.picking"]._fields
        ):
            picking_vals["wms_valeur_declaree"] = 1000.0
        pickings = self.env["stock.picking"].with_company(company)
        if picking_code == "outgoing":
            # Une sortie ne naît que d'une demande (wms_outbound_request) ;
            # la fixture la crée en superutilisateur, puis la rend à
            # l'utilisateur du test : son origine n'est pas ce qu'on prouve ici.
            picking = pickings.sudo().create(picking_vals).sudo(False)
        else:
            picking = pickings.create(picking_vals)
        move = (
            self.env["stock.move"]
            .with_company(company)
            .create(
                {
                    "picking_id": picking.id,
                    "product_id": product.id,
                    "uom_id": product.uom_id.id,
                    "product_uom_qty": quantity,
                    "location_id": source_location.id,
                    "location_dest_id": destination_location.id,
                    "company_id": company.id,
                }
            )
        )
        picking.action_confirm()
        pallets = (
            self._handled_pallets(pallet_count, owner, company, product)
            if pallet_count
            else None
        )
        self._set_picking_done_quantity(move, picking, product, quantity, pallets)
        if picking_code != "incoming" and (
            "barcode_scanned" in self.env["stock.move.line"]._fields
        ):
            # TASK-104 : si `wms_scan_enforce` est installé (avec sa
            # dépendance `stock_barcodes`), le type de sortie est armé par
            # défaut — un scan réel sur ce funnel partagé, plutôt qu'un
            # désarmement du type d'opération. Ce module ne dépend pas de
            # `wms_scan_enforce` : le champ peut être absent.
            screen_scan(move.move_line_ids).write({"barcode_scanned": True})
        self._validate_fixture_picking(picking)
        picking.write({"date_done": done_at})
        picking.move_line_ids.write({"date": done_at})
        return picking

    def _create_done_outgoing(self, company, owner, quantity, done_at, pallet_count=0):
        return self._create_done_picking(
            company, owner, quantity, done_at, pallet_count=pallet_count
        )

    def _create_storage_contract(self, company_data, owner, product, name, date_start):
        company = company_data["company"]
        contract = self.env["contract.contract"].create(
            {
                "name": name,
                "partner_id": owner.id,
                "company_id": company.id,
                "currency_id": company.currency_id.id,
                "journal_id": company_data["default_journal_sale"].id,
                "date_start": date_start,
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "storage",
                "rate_storage": 10.0,
            }
        ).action_validate()
        line = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": product.id,
                "name": "%s storage" % name,
                "qty_type": "wms_storage",
                "price_unit": 10.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": date_start,
            }
        )
        contract.action_wms_validate()
        return contract, line

    def _billed_month_period(self):
        """La période que la production facture — le mois révolu.

        Cette fixture recalculait la formule à l'identique : elle suivait le
        code au lieu de le contraindre, si bien qu'un changement de
        sémantique passait au vert des deux côtés sans que rien ne le
        signale. Elle interroge désormais la production, pour qu'il n'y ait
        qu'une seule formule dans le dépôt.
        """
        return self.env["contract.contract"]._wms_billing_period()

    def _two_company_storage_context(self):
        self.contract.active = False
        other_data = self.setup_other_company(name="TASK-057 second billing company")
        other_company = other_data["company"]
        self.env.user.company_ids = [Command.link(other_company.id)]
        owner = self.env["res.partner"].create({"name": "Shared two-company owner"})
        owner.with_company(other_company).property_account_receivable_id = other_data[
            "default_account_receivable"
        ]
        self.product.with_company(
            other_company
        ).property_account_income_id = other_data["default_account_revenue"]
        self.product.taxes_id = [Command.clear()]
        return other_data, other_company, owner

    def _setup_two_company_month_end_storage(self, current_qty, other_qty):
        other_data, other_company, owner = self._two_company_storage_context()
        period_start, period_end = self._billed_month_period()
        current_contract, current_line = self._create_storage_contract(
            self.company_data,
            owner,
            self.product,
            "TASK-057 current company storage",
            period_start,
        )
        other_contract, other_line = self._create_storage_contract(
            other_data,
            owner,
            self.product,
            "TASK-057 other company storage",
            period_start,
        )
        done_at = datetime.datetime.combine(period_start, datetime.time(12))
        self._create_done_picking(
            self.env.company,
            owner,
            current_qty,
            done_at,
            picking_code="incoming",
            product=self.product,
        )
        self._create_done_picking(
            other_company,
            owner,
            other_qty,
            done_at,
            picking_code="incoming",
            product=self.product,
        )
        # L'assiette du Stock facturable se compte par palette (INV-119) : la réception
        # physique ci-dessus alimente le relevé d'inventaire, les palettes
        # ci-dessous alimentent la facturation. Une par unité reçue, dans la
        # société qui la détient — la ségrégation client/société de l'assiette
        # passe par ``wms.pallet.owner_id`` et ``company_id``, jamais par le
        # propriétaire d'un quant.
        self._wms_pallets(
            current_qty,
            owner=owner,
            company=self.env.company,
            received_on=done_at,
        )
        self._wms_pallets(
            other_qty,
            owner=owner,
            company=other_company,
            received_on=done_at,
        )
        return {
            "owner": owner,
            "period_start": period_start,
            "period_end": period_end,
            "current_contract": current_contract,
            "current_line": current_line,
            "other_contract": other_contract,
            "other_line": other_line,
            "other_company": other_company,
        }

    def _validate_and_confirm(self):
        self.contract.action_wms_validate()
        self.assertEqual(self.contract.x_wms_validation_state, "validated")

    def _cross_company_accounting(self):
        other_company = self.env["res.company"].create(
            {
                "name": "TASK-057 Invoice EUR Company",
                "currency_id": self.env.ref("base.EUR").id,
                "country_id": self.env.ref("base.ma").id,
            }
        )
        self.env.user.company_ids = [Command.link(other_company.id)]
        revenue_account = self.env["account.account"].create(
            {
                "code": "T57001",
                "name": "TASK-057 Other Company Revenue",
                "account_type": "income",
                "company_ids": [Command.link(other_company.id)],
            }
        )
        receivable_account = self.env["account.account"].create(
            {
                "code": "T57101",
                "name": "TASK-057 Other Company Receivable",
                "account_type": "asset_receivable",
                "reconcile": True,
                "company_ids": [Command.link(other_company.id)],
            }
        )
        journal = self.env["account.journal"].create(
            {
                "name": "TASK-057 EUR Sales Journal",
                "code": "T57E",
                "type": "sale",
                "company_id": other_company.id,
                "default_account_id": revenue_account.id,
            }
        )
        tax_group = self.env["account.tax.group"].create(
            {"name": "TASK-057 EUR Tax Group", "company_id": other_company.id}
        )
        sale_tax = self.env["account.tax"].create(
            {
                "name": "TASK-057 EUR Sale Tax 20%",
                "amount": 20.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": other_company.id,
                "country_id": other_company.account_fiscal_country_id.id,
                "tax_group_id": tax_group.id,
            }
        )
        return other_company, revenue_account, receivable_account, journal, sale_tax

    def _cross_company_contract(
        self, company, owner, journal, currency, revenue_account, sale_tax
    ):
        contract = self.env["contract.contract"].create(
            {
                "name": "TASK-057 EUR Contract",
                "partner_id": owner.id,
                "company_id": company.id,
                "journal_id": journal.id,
                "currency_id": currency.id,
                "date_start": self.period_start,
            }
        )
        for tariff_model, values in (
            # Règle de fin de mois posée ici, et non héritée des défauts du
            # tarif : ces défauts sont des valeurs du déploiement.
            (
                "storage",
                {
                    "rate_storage": 10.0,
                    "late_rule": "fixed_day_23",
                    "late_rule_fixed_day": 23,
                    "rate_storage_late": 100.0,
                },
            ),
            ("handling", {"rate_handling_in": 0.0, "rate_handling_out": 20.0}),
        ):
            self.env["wms.tariff.config"].create(
                {"contract_id": contract.id, "tariff_model": tariff_model, **values}
            ).action_validate()
        self.product.with_company(company).property_account_income_id = revenue_account
        self.product.taxes_id = [Command.set(sale_tax.ids)]
        lines = self.env["contract.line"].create(
            [
                {
                    "contract_id": contract.id,
                    "product_id": self.product.id,
                    "name": name,
                    "qty_type": qty_type,
                    "price_unit": price,
                    "recurring_rule_type": "monthly",
                    "recurring_interval": 1,
                    "date_start": self.period_start,
                }
                for name, qty_type, price in (
                    ("EUR Storage", "wms_storage", 10.0),
                    ("EUR Handling", "wms_handling", 1.0),
                )
            ]
        )
        return contract, lines.filtered(lambda line: line.qty_type == "wms_handling")

    def _seed_cross_company_evidence(self, company, owner):
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", company.id)], limit=1
        ) or self.env["stock.warehouse"].create(
            {"name": "TASK-057 EUR Warehouse", "code": "T57E", "company_id": company.id}
        )
        for target_company, location, quantity in (
            (company, warehouse.lot_stock_id, 3.0),
            (self.env.company, self.internal_loc, 97.0),
        ):
            with_snapshot_creation_capability(self.env["wms.stock.snapshot"]).create(
                {
                    "date": self.period_end,
                    "owner_id": owner.id,
                    "location_id": location.id,
                    "product_id": self.product.id,
                    "qty": quantity,
                    "snapshot_type": "monthly",
                    "company_id": target_company.id,
                }
            )
        done_at = datetime.datetime(2026, 5, 10, 12, 0, 0)
        # 3 palettes dans la société du contrat : l'assiette du Stock facturable de cette
        # société vaut donc 3, exactement ce que la ligne de relevé portait.
        # Les 97 palettes de l'autre société ne sont volontairement PAS
        # créées : l'assertion du test porte sur la ségrégation par société,
        # et elle serait vide de sens si les deux assiettes coïncidaient.
        self._wms_pallets(3, owner=owner, company=company, received_on=done_at)
        # Manutention à la palette : 2 palettes sorties dans la société du
        # contrat (2 × 20 = 40), 11 dans l'autre, qui ne doivent pas compter.
        self._create_done_outgoing(company, owner, 2.0, done_at, pallet_count=2)
        self._create_done_outgoing(
            self.env.company, owner, 11.0, done_at, pallet_count=11
        )

    def _assert_cross_company_invoice(
        self, move, company, currency, journal, revenue_account, sale_tax, handling_line
    ):
        self.assertEqual(move.company_id, company)
        self.assertEqual(move.currency_id, currency)
        self.assertEqual(move.journal_id, journal)
        self.assertTrue(move.invoice_line_ids.mapped("account_id") == revenue_account)
        self.assertTrue(move.invoice_line_ids.mapped("tax_ids") == sale_tax)
        storage_line = move.invoice_line_ids.filtered(
            lambda item: item.contract_line_id.qty_type == "wms_storage"
        )
        handling_invoice_line = move.invoice_line_ids.filtered(
            lambda item: item.contract_line_id == handling_line
        )
        self.assertEqual(storage_line.quantity, 3.0)
        self.assertEqual(handling_invoice_line.quantity, 40.0)
        self.assertEqual(move.amount_untaxed, 70.0)

    def _snapshot_failure_hooks(self, snapshot_model, data):
        model_class = type(snapshot_model)
        original_compute = model_class._compute_qty_at_date
        original_create = model_class.create
        partial_snapshot_ids = []
        max_location_id = (
            self.env["stock.location"].search([], order="id desc", limit=1).id
        )
        invalid_location_id = max_location_id + 1_000_000

        def compute_with_real_orm_failure(records, snapshot_date, owner_id=None):
            quantities = original_compute(records, snapshot_date, owner_id=owner_id)
            if records.env.company == self.env.company:
                quantities = dict(quantities)
                quantities[
                    (
                        data["owner"].id,
                        invalid_location_id,
                        self.product.id,
                        False,
                    )
                ] = 1.0
            return quantities

        def track_real_snapshot_creates(records, vals_list):
            snapshots = original_create(records, vals_list)
            if records.env.company == self.env.company:
                partial_snapshot_ids.extend(snapshots.ids)
            return snapshots

        return (
            model_class,
            original_compute,
            partial_snapshot_ids,
            compute_with_real_orm_failure,
            track_real_snapshot_creates,
        )

    def _assert_failed_company_has_no_invoice_evidence(self, snapshot, data):
        failed_move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", data["current_contract"].id)]
        )
        self.assertFalse(failed_move)
        self.assertFalse(
            self.env["account.move.line"].search(
                [
                    (
                        "contract_line_id",
                        "in",
                        data["current_contract"].contract_line_ids.ids,
                    )
                ]
            )
        )
        valid_move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", data["other_contract"].id)]
        )
        self.assertTrue(valid_move)
        self.assertEqual(valid_move.invoice_line_ids.quantity, 7.0)
