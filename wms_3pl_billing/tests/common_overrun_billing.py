# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
"""TASK-057 — Facturation du dépassement forfaitaire, côté
``wms_3pl_billing`` : la ligne de facture produite par
``contract.line._wms_forfait_overflow_episodes`` et la sécurité
transactionnelle de ``wms.overrun.episode.billed`` (INV-040).

Sauté si ``wms_forfait_overrun`` n'est pas installé (voir
``setUpClass`` ci-dessous) : ``wms_3pl_billing`` ne dépend pas de ce
module (dépendance inverse, TASK-056), donc ce fichier de tests doit
rester silencieux — pas en échec — sur une installation autonome. Le
calcul de repli (naïf, sans occupation) est couvert dans
``test_wms_3pl_billing.py`` (``_wms_forfait_overflow_legacy``).
"""

import datetime
import unittest
from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.product.models.product_template import ProductTemplate


def _wms_category_vals(env):
    if "wms_zone_category_id" not in env["product.template"]._fields:
        return {}
    category = env.ref("wms_onssa_ma.cat_alimentaire_ambiant", raise_if_not_found=False)
    return {"wms_zone_category_id": category.id} if category else {}


def _backfill_category_on_create(original_create):
    """Supply the required ONSSA category to products from Odoo's fixture."""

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
class TestWmsOverrunBillingBase(AccountTestInvoicingCommon):
    """Fixtures communes : owner, contrat forfait validé, tarif de dépassement."""

    @classmethod
    def _wms_disable_tier_validation(cls):
        if "tier.definition" not in cls.env:
            return
        cls.env["tier.definition"].search(
            [("model_id.model", "=", "stock.picking")]
        ).unlink()

    @classmethod
    def setUpClass(cls):
        with patch.object(
            ProductTemplate,
            "create",
            _backfill_category_on_create(ProductTemplate.create),
        ):
            super().setUpClass()
        if "wms.occupancy.record" not in cls.env:
            raise unittest.SkipTest(
                "wms_forfait_overrun n'est pas installé — TASK-057 "
                "délègue la machine à états à ce module (voir "
                "contract_line._wms_forfait_overflow)."
            )
        cls._wms_disable_tier_validation()
        cls.Occupancy = cls.env["wms.occupancy.record"]
        cls.Episode = cls.env["wms.overrun.episode"]

        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Dépassement TASK-057"}
        )
        cls.billing_product = cls.product_a
        cls.contract = cls.env["contract.contract"].create(
            {
                "name": "Contrat Dépassement",
                "partner_id": cls.owner.id,
                "company_id": cls.env.company.id,
                # Doit couvrir les dates de test (mai 2026) : contract.
                # contract.date_start vaut sinon la date du jour, ce qui
                # ferait paraître ces dates hors contrat aux yeux de
                # _contract_covers_datetime — et donc invisibles au
                # contrôle de continuité (aucun trou ne serait jamais
                # détecté, silencieusement).
                "date_start": datetime.date(2026, 1, 1),
            }
        )
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_resp_admin")
        cls.env.user.group_ids |= cls.env.ref("wms_3pl_billing.group_dg")
        cls.contract.action_wms_validate()

    def _tariff(
        self, forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0
    ):
        tariff = self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "forfait",
                "forfait_amount": forfait_amount,
                "forfait_threshold": forfait_threshold,
                "rate_overflow": rate_overflow,
            }
        )
        tariff.action_validate()
        return tariff

    def _forfait_line(self, date_start=None, contract=None):
        contract = contract or self.contract
        return self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": self.billing_product.id,
                "name": "Forfait 3PL",
                "qty_type": "wms_forfait",
                "quantity": 1.0,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": date_start or datetime.date(2026, 1, 1),
            }
        )

    def _full_series(
        self,
        start_dt,
        overrun_counts,
        threshold=1000.0,
        owner=None,
        contract=None,
        surplus_value=0.0,
        overrun_pallets=None,
    ):
        """Série horaire continue et contrôlée (voir wms_forfait_overrun's
        _hourly_series : mêmes garanties, overrun_pallet_ids vide)."""
        owner = owner or self.owner
        contract = contract or self.contract
        vals_list = [
            {
                "owner_id": owner.id,
                "contract_id": contract.id,
                "record_datetime": start_dt + timedelta(hours=i),
                "pallet_count": threshold + overrun,
                "threshold": threshold,
                "company_id": contract.company_id.id,
                "overrun_pallet_ids": [
                    Command.set(
                        overrun_pallets.ids if overrun and overrun_pallets else []
                    )
                ],
                "surplus_declared_value": surplus_value if overrun else 0.0,
            }
            for i, overrun in enumerate(overrun_counts)
        ]
        return self.Occupancy.sudo().create(vals_list)

    def _create_evidence_pallets(self, count, declared_value, name_prefix):
        product = self.env["product.product"].create(
            {
                "name": "%s product" % name_prefix,
                "is_storable": True,
                **_wms_category_vals(self.env),
            }
        )
        packages = self.env["stock.package"].create(
            [{"name": "%s-%s" % (name_prefix, index)} for index in range(count)]
        )
        # Le stock de la société des palettes : le colis donne la sienne.
        location = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        ).lot_stock_id
        # Test fixture only: quant creation is a stock-manager operation.
        self.env["stock.quant"].sudo().create(
            [
                {
                    "product_id": product.id,
                    "location_id": location.id,
                    "quantity": 1.0,
                    "package_id": package.id,
                }
                for package in packages
            ]
        )
        dimension = self.env.ref("wms_pallet.pallet_dimension_euro")
        return self.env["wms.pallet"].create(
            [
                {
                    "owner_id": self.owner.id,
                    "product_id": product.id,
                    "dimension_id": dimension.id,
                    "carton_qty": 1,
                    "package_id": package.id,
                    "reception_datetime": datetime.datetime(2026, 5, 1)
                    + timedelta(seconds=index),
                    "declared_value": declared_value,
                    "state": "stored",
                }
                for index, package in enumerate(packages)
            ]
        )

    def _full_month_series(self, year, month, overrun_block, threshold=1000.0):
        """Couvre TOUTES les heures du mois avec un unique bloc en
        dépassement ``overrun_block = (start_hour_index, list_of_overruns)``,
        le reste à 0. Nécessaire pour tout test passant par
        ``action_wms_billing_month_end`` (période = mois calendaire complet,
        aucun trou toléré par la continuité — TASK-057, FLOW-023 chemin
        d'erreur).

        Refuse un mois non clos. Cette fixture fabriquait une heure de relevé
        pour chaque heure du mois, **futur compris** : précisément la donnée
        que la tâche horaire de production ne peut pas avoir produite en
        milieu de mois. C'est pourquoi le mode de panne « un client au
        forfait sans aucune facture » n'est jamais sorti de la suite.
        """
        first = datetime.date(year, month, 1)
        if first >= datetime.date.today().replace(day=1):
            raise AssertionError(
                "Cette série couvre un mois non clos : la production ne "
                "facture que le mois révolu, et le relevé horaire ne peut "
                "pas avoir produit des heures à venir. Utiliser le mois "
                "précédent."
            )
        if month == 12:
            next_first = datetime.date(year + 1, 1, 1)
        else:
            next_first = datetime.date(year, month + 1, 1)
        hours_in_month = int((next_first - first).days * 24)
        start_dt = datetime.datetime.combine(first, datetime.time.min)

        start_idx, block_counts = overrun_block
        overrun_counts = [0] * hours_in_month
        for offset, value in enumerate(block_counts):
            idx = start_idx + offset
            if idx < hours_in_month:
                overrun_counts[idx] = value
        return (
            self._full_series(start_dt, overrun_counts, threshold=threshold),
            first,
            next_first - timedelta(days=1),
        )

    def _evidence_linked_overrun_move(self):
        self._tariff(
            forfait_amount=5000.0,
            forfait_threshold=1000.0,
            rate_overflow=220.0,
        )
        contract_line = self._forfait_line(date_start=datetime.date(2026, 5, 1))
        self._full_series(datetime.datetime(2026, 5, 1), [200] * 60 + [0] * 12)
        move = self.env["contract.contract"]._generate_invoice_draft(
            self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
        )
        forfait_lines = move.invoice_line_ids.filtered(
            lambda line: line.contract_line_id == contract_line
        )
        # INV-110 : une ligne de contrat « Forfait » produit deux lignes de
        # facture les mois de dépassement. La pièce que l'épisode vise — donc
        # celle que ces tests protègent contre toute mutation — est la ligne
        # de DEPASSEMENT, pas celle du forfait.
        self.assertEqual(len(forfait_lines), 2)
        linked_line = forfait_lines.filtered(
            lambda line: line.wms_forfait_portion == "overrun"
        )
        self.assertEqual(len(linked_line), 1)
        self.assertTrue(self.Episode.search([("invoice_line_id", "=", linked_line.id)]))
        return move, linked_line

    def _assert_financial_mutations_rejected(self, record, mutations, model):
        for field_name, value in mutations.items():
            with (
                self.subTest(model=model, field=field_name),
                self.assertRaises(UserError),
            ):
                record.write({field_name: value})

    def _renewed_forfait_contract(self):
        contract = self.env["contract.contract"].create(
            {
                "name": "Contrat renouvelé Dépassement",
                "partner_id": self.owner.id,
                "company_id": self.env.company.id,
                "date_start": datetime.date(2026, 5, 4),
                "wms_date_start": datetime.date(2026, 5, 4),
                "wms_date_end": datetime.date(2026, 5, 6),
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 7000.0,
                "forfait_threshold": 1000.0,
                "rate_overflow": 330.0,
            }
        ).action_validate()
        line = self._forfait_line(
            contract=contract, date_start=datetime.date(2026, 5, 4)
        )
        line.write({"name": "Forfait renouvelé", "date_end": datetime.date(2026, 5, 6)})
        contract.action_wms_validate()
        return contract
