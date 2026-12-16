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
from datetime import timedelta
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common_overrun_billing import TestWmsOverrunBillingBase
from .scan_mark import screen_scan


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
class TestOverrunBillingTransactionSafety(TestWmsOverrunBillingBase):
    """TASK-057's mandatory transaction-safety test — même patron que
    TASK-055's F-1 fix cycle (test_pallet_valuation.py,
    test_move_create_failure_after_insurance_leaves_flag_untouched)."""

    def _two_billable_current_month(self):
        """Deux épisodes facturables dans le mois que la production facture.

        Ce helper recalculait le mois courant. Depuis que la facturation
        vise le mois révolu, sa série tombait hors période et les épisodes
        n'étaient jamais facturés.
        """
        period_start, period_end = self.env["contract.contract"]._wms_billing_period()
        next_first = period_end + timedelta(days=1)
        counts = [0] * ((next_first - period_start).days * 24)
        counts[24:84] = [200] * 60
        counts[120:180] = [300] * 60
        start = datetime.datetime.combine(period_start, datetime.time.min)
        self._full_series(start, counts)
        self.Episode.sudo()._sync_episodes(
            self.owner.id,
            self.contract.id,
            start,
            datetime.datetime.combine(period_end, datetime.time.max),
        )
        return self.Episode.search(
            [
                ("contract_id", "=", self.contract.id),
                ("state", "=", "billable"),
                ("billed", "=", False),
            ]
        )

    def _configure_handling_line(self, name, date_start, rate_handling_in=0.0):
        self.env["wms.tariff.config"].create(
            {
                "contract_id": self.contract.id,
                "tariff_model": "handling",
                "rate_handling_in": rate_handling_in,
                "rate_handling_out": 20.0,
            }
        ).action_validate()
        return self.env["contract.line"].create(
            {
                "contract_id": self.contract.id,
                "product_id": self.billing_product.id,
                "name": name,
                "qty_type": "wms_handling",
                "quantity": 1.0,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": date_start,
            }
        )

    def _done_handling_picking(self, line_owner, product_name, done_at):
        product = self.env["product.product"].create(
            {"name": product_name, "is_storable": True, **_wms_category_vals(self.env)}
        )
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.env.company.id)], limit=1
        )
        customer = self.env.ref("stock.stock_location_customers")
        # Une sortie ne naît que d'une demande (wms_outbound_request) ; la
        # fixture la crée en superutilisateur, puis la rend à l'utilisateur du
        # test : son origine n'est pas ce que ce test prouve.
        picking = self.env["stock.picking"].sudo().create(
            {
                "partner_id": self.owner.id,
                "picking_type_id": warehouse.out_type_id.id,
                "location_id": warehouse.lot_stock_id.id,
                "location_dest_id": customer.id,
            }
        ).sudo(False)
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "product_uom_qty": 2.0,
                "location_id": warehouse.lot_stock_id.id,
                "location_dest_id": customer.id,
            }
        )
        picking.action_confirm()
        move_line = self.env["stock.move.line"].create(
            {
                "move_id": move.id,
                "picking_id": picking.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "quantity": 2.0,
                "owner_id": line_owner.id if line_owner else False,
                "location_id": warehouse.lot_stock_id.id,
                "location_dest_id": customer.id,
            }
        )
        if "barcode_scanned" in self.env["stock.move.line"]._fields:
            # TASK-104 : si `wms_scan_enforce` est installé (avec sa
            # dépendance `stock_barcodes`), le type de sortie est armé par
            # défaut — un scan réel, plutôt qu'un désarmement. Écrit après
            # coup : cette ligne n'est jamais passée par `action_assign()`,
            # donc `quantity_product_uom` (compute stocké, dépend de
            # `quantity`) ne s'est pas encore réconcilié avec la quantité
            # posée ci-dessus au moment de la création. Ce module ne dépend
            # pas de `wms_scan_enforce` : le champ peut être absent.
            move_line = screen_scan(move_line)
            move_line.barcode_scanned = True
            move_line.barcode_scan_state = "done"
        picking.with_context(skip_backorder=True).button_validate()
        picking.write({"date_done": done_at})
        picking.move_line_ids.write({"date": done_at})
        return picking

    def _valid_batch_contract(self, period_start, period_end):
        owner = self.env["res.partner"].create({"name": "Valid batch owner"})
        contract = self.env["contract.contract"].create(
            {
                "name": "Valid batch contract",
                "partner_id": owner.id,
                "company_id": self.env.company.id,
                "date_start": period_start,
            }
        )
        self.env["wms.tariff.config"].create(
            {
                "contract_id": contract.id,
                "tariff_model": "forfait",
                "forfait_amount": 7000.0,
                "forfait_threshold": 1000.0,
                "rate_overflow": 0.0,
            }
        ).action_validate()
        self._forfait_line(contract=contract, date_start=period_start)
        contract.action_wms_validate()
        self._full_series(
            datetime.datetime.combine(period_start, datetime.time.min),
            [0] * ((period_end - period_start).days * 24 + 24),
            owner=owner,
            contract=contract,
        )
        return contract

    def test_move_create_failure_after_overrun_computation_leaves_flag_untouched(self):
        """A move-create failure must roll back episode state and records."""
        self._tariff(
            forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0
        )
        self._forfait_line(date_start=datetime.date(2026, 1, 1))

        facture = self.env["contract.contract"]._wms_billing_period()[0]
        _series, period_start, period_end = self._full_month_series(
            facture.year, facture.month, overrun_block=(24, [200] * 60)
        )

        move_count_before = self.env["account.move"].search_count(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        episode_count_before_billed = self.Episode.search_count(
            [("owner_id", "=", self.owner.id), ("billed", "=", True)]
        )
        episode_count_before = self.Episode.search_count(
            [("owner_id", "=", self.owner.id), ("contract_id", "=", self.contract.id)]
        )

        with patch.object(
            type(self.env["account.move"]),
            "create",
            side_effect=RuntimeError("TASK-057: simulated create() failure"),
        ):
            self.env["contract.contract"].action_wms_billing_month_end()

        self.assertEqual(
            self.env["account.move"].search_count(
                [("x_wms_contract_id", "=", self.contract.id)]
            ),
            move_count_before,
        )
        self.assertEqual(
            self.Episode.search_count(
                [("owner_id", "=", self.owner.id), ("billed", "=", True)]
            ),
            episode_count_before_billed,
        )
        self.assertEqual(
            self.Episode.search_count(
                [
                    ("owner_id", "=", self.owner.id),
                    ("contract_id", "=", self.contract.id),
                ]
            ),
            episode_count_before,
        )

    def test_mark_billed_failure_rolls_back_created_invoice_and_episode_links(self):
        """A post-create failure rolls back the whole contract billing unit."""
        self._tariff(
            forfait_amount=5000.0,
            forfait_threshold=1000.0,
            rate_overflow=220.0,
        )
        self._forfait_line(date_start=datetime.date(2026, 1, 1))
        billable = self._two_billable_current_month()
        self.assertEqual(len(billable), 2)
        move_count_before = self.env["account.move"].search_count(
            [("x_wms_contract_id", "=", self.contract.id)]
        )

        original_mark_billed = type(billable)._wms_mark_billed

        def partially_link_then_fail(episodes, invoice_line):
            original_mark_billed(episodes[:1], invoice_line)
            raise RuntimeError("TASK-057: post-create partial-link failure")

        with patch.object(type(billable), "_wms_mark_billed", partially_link_then_fail):
            self.env["contract.contract"].action_wms_billing_month_end()

        billable.invalidate_recordset()
        self.assertEqual(
            self.env["account.move"].search_count(
                [("x_wms_contract_id", "=", self.contract.id)]
            ),
            move_count_before,
        )
        self.assertFalse(billable.filtered("billed"))
        self.assertFalse(billable.mapped("invoice_line_id"))

    def test_direct_generation_rolls_back_move_and_partial_episode_link(self):
        self._tariff(rate_overflow=220.0)
        self._forfait_line(date_start=datetime.date(2026, 5, 1))
        self._full_series(datetime.datetime(2026, 5, 1), [200] * 60 + [0] * 12)
        self.Episode.sudo()._sync_episodes(
            self.owner.id,
            self.contract.id,
            datetime.datetime(2026, 5, 1),
            datetime.datetime(2026, 5, 3, 23, 59, 59),
        )
        billable = self.Episode.search(
            [("contract_id", "=", self.contract.id), ("state", "=", "billable")]
        )
        self.assertEqual(len(billable), 1)
        move_count = self.env["account.move"].search_count(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        ContractModel = type(self.env["contract.contract"])
        original_link = ContractModel._wms_link_overrun_episode_invoice_lines

        def link_then_fail(contract_model, invoice_move):
            original_link(contract_model, invoice_move)
            raise RuntimeError("TASK-057 direct caller link failure")

        with (
            patch.object(
                ContractModel,
                "_wms_link_overrun_episode_invoice_lines",
                link_then_fail,
            ),
            self.assertRaisesRegex(RuntimeError, "direct caller link failure"),
        ):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 3)
            )

        billable.invalidate_recordset()
        self.assertFalse(billable.billed)
        self.assertFalse(billable.invoice_line_id)
        self.assertEqual(
            self.env["account.move"].search_count(
                [("x_wms_contract_id", "=", self.contract.id)]
            ),
            move_count,
        )
        self.assertTrue(self.env["res.partner"].create({"name": "Transaction alive"}))

    def test_public_month_end_action_rejects_unauthorized_user(self):
        unauthorized = new_test_user(
            self.env,
            login="task057_unauthorized_billing_rpc",
            groups="base.group_user",
        )
        with self.assertRaises(AccessError):
            self.env["contract.contract"].with_user(
                unauthorized
            ).action_wms_billing_month_end()

    def test_contract_advisory_lock_blocks_second_transaction(self):
        Contract = self.env["contract.contract"]
        Contract._wms_lock_billing_contract(self.contract)
        with self.registry.cursor() as second_cr:
            second_cr.execute(
                "SELECT pg_try_advisory_xact_lock(%s, %s)",
                (Contract._WMS_BILLING_LOCK_NAMESPACE, self.contract.id),
            )
            self.assertFalse(second_cr.fetchone()[0])

    def test_month_end_replay_does_not_duplicate_contract_period_invoice(self):
        self._tariff(
            forfait_amount=5000.0, forfait_threshold=1000.0, rate_overflow=220.0
        )
        self._forfait_line(date_start=datetime.date(2026, 1, 1))
        facture = self.env["contract.contract"]._wms_billing_period()[0]
        self._full_month_series(
            facture.year, facture.month, overrun_block=(24, [200] * 60)
        )
        Contract = self.env["contract.contract"]
        Contract.action_wms_billing_month_end()
        move = self.env["account.move"].search(
            [
                ("x_wms_contract_id", "=", self.contract.id),
                ("x_wms_period_start", "=", facture),
            ],
            limit=1,
        )
        # INV-110 : deux lignes les mois de dépassement. La ligne-preuve, celle
        # que l'épisode vise et que la protection financière couvre, est celle
        # du dépassement.
        linked_line = move.invoice_line_ids.filtered(
            lambda line: line.wms_forfait_portion == "overrun"
        )
        self.assertEqual(len(linked_line), 1)
        with self.assertRaises(UserError):
            move.write({"x_wms_period_start": facture.replace(day=2)})
        with self.assertRaises(UserError):
            linked_line.write({"quantity": linked_line.quantity + 1})
        Contract.action_wms_billing_month_end()
        self.assertEqual(
            self.env["account.move"].search_count(
                [
                    ("x_wms_contract_id", "=", self.contract.id),
                    ("x_wms_period_start", "=", facture),
                ]
            ),
            1,
        )

    def test_contradictory_handling_owner_rolls_back_contract_and_batch_continues(self):
        self._tariff(rate_overflow=220.0)
        self._forfait_line(date_start=datetime.date(2026, 1, 1))
        facture = self.env["contract.contract"]._wms_billing_period()[0]
        _series, period_start, period_end = self._full_month_series(
            facture.year, facture.month, overrun_block=(24, [200] * 60)
        )
        self._configure_handling_line(
            "Handling with malformed ownership evidence",
            datetime.date(2026, 1, 1),
            rate_handling_in=10.0,
        )
        contradictory_owner = self.env["res.partner"].create(
            {"name": "Contradictory handling owner"}
        )
        done_at = datetime.datetime.combine(period_start, datetime.time(12))
        self._done_handling_picking(
            contradictory_owner, "Malformed owner stock", done_at
        )
        valid_contract = self._valid_batch_contract(period_start, period_end)
        self.env["contract.contract"].action_wms_billing_month_end()
        failed_moves = self.env["account.move"].search(
            [("x_wms_contract_id", "=", self.contract.id)]
        )
        valid_move = self.env["account.move"].search(
            [("x_wms_contract_id", "=", valid_contract.id)]
        )
        self.assertFalse(failed_moves)
        self.assertFalse(
            self.Episode.search(
                [("contract_id", "=", self.contract.id), ("billed", "=", True)]
            )
        )
        self.assertTrue(valid_move)
        # Total facturé, parts confondues : depuis INV-110 une ligne de contrat
        # « Forfait » produit deux lignes de facture les mois de dépassement.
        self.assertEqual(
            sum(valid_move.invoice_line_ids.mapped("price_subtotal")), 7000.0
        )

    def test_positive_handling_line_without_owner_fails_closed(self):
        self._configure_handling_line(
            "Missing owner handling", datetime.date(2026, 5, 1)
        )
        self._done_handling_picking(
            False, "Missing owner stock", datetime.datetime(2026, 5, 2, 12)
        )
        with self.assertRaisesRegex(UserError, "owner evidence"):
            self.env["contract.contract"]._generate_invoice_draft(
                self.contract, datetime.date(2026, 5, 1), datetime.date(2026, 5, 31)
            )
        self.assertFalse(
            self.env["account.move"].search(
                [("x_wms_contract_id", "=", self.contract.id)]
            )
        )
        self.assertFalse(
            self.Episode.search(
                [("contract_id", "=", self.contract.id), ("billed", "=", True)]
            )
        )
        self.assertTrue(self.env["res.partner"].create({"name": "Still usable"}))
