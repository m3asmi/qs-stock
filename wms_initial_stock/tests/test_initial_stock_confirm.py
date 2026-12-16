# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Confirming an initial stock import: what it creates, and nothing else."""
from datetime import date, datetime
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import HEADER, InitialStockCase


@tagged("post_install", "-at_install")
class TestInitialStockConfirm(InitialStockCase):
    def _confirmed(self):
        """Two pallets: one of a lot-tracked article found by client code and
        location barcode, one of an untracked article found by client name and
        location full name."""
        record = self._import(
            [
                HEADER,
                self._row(lot="LOT-A", pallet_ref="CP-A"),
                self._row(
                    client="Client Sans Code",
                    article="ART-IS-2",
                    lot="",
                    dlc=date(2027, 1, 31),
                    location=self.bin_2.complete_name,
                    cartons=25,
                    quantity=25,
                    entry=date(2026, 8, 15),
                    value="",
                ),
            ]
        )
        self.assertEqual(record.state, "analyzed")
        self.assertEqual(set(record.line_ids.mapped("state")), {"valid"})
        record.action_confirm()
        return record

    def _pallet(self, record, sequence):
        return self._line(record, sequence).pallet_id

    def test_valid_file_creates_stored_pallets_at_their_locations(self):
        record = self._confirmed()
        self.assertEqual(record.state, "confirmed")
        self.assertEqual(set(record.line_ids.mapped("state")), {"imported"})
        first, second = self._pallet(record, 1), self._pallet(record, 2)
        self.assertEqual(record.pallet_ids, first | second)
        self.assertRecordValues(
            first | second,
            [
                {
                    "state": "stored",
                    "owner_id": self.owner.id,
                    "product_id": self.lot_article.id,
                    "location_id": self.bin_1.id,
                    "carton_qty": 40,
                    "residual_carton_qty": 40,
                    "is_open": False,
                    "expiry_date": date(2027, 6, 30),
                    "reception_datetime": datetime(2026, 9, 10, 12, 0),
                    "client_ref": "CP-A",
                    "declared_value": 12000.0,
                },
                {
                    "state": "stored",
                    "owner_id": self.owner_by_name.id,
                    "product_id": self.plain_article.id,
                    "location_id": self.bin_2.id,
                    "carton_qty": 25,
                    "residual_carton_qty": 25,
                    "is_open": False,
                    "expiry_date": date(2027, 1, 31),
                    "reception_datetime": datetime(2026, 8, 15, 12, 0),
                    "client_ref": False,
                    "declared_value": 0.0,
                },
            ],
        )
        self.assertEqual(first.lot_id.name, "LOT-A")
        self.assertEqual(first.lot_id.product_id, self.lot_article)
        self.assertFalse(second.lot_id, "an untracked article has no lot")
        for pallet in first | second:
            self.assertTrue(pallet.name.startswith("PAL-"), "numbered by its sequence")
            self.assertEqual(pallet.package_id.name, pallet.name)
            self.assertEqual(pallet.barcode, pallet.name)

    def test_each_pallet_has_its_stock_in_its_package_through_one_done_move(self):
        record = self._confirmed()
        moves = self.env["stock.move"].search([("reference", "=", record.name)])
        self.assertEqual(len(moves), 2, "one inventory move per pallet")
        self.assertEqual(set(moves.mapped("state")), {"done"})
        self.assertTrue(all(moves.mapped("is_inventory")))
        for sequence, location, lot_name in ((1, self.bin_1, "LOT-A"), (2, self.bin_2, False)):
            pallet = self._pallet(record, sequence)
            move_line = moves.move_line_ids.filtered(
                lambda line, package=pallet.package_id: line.result_package_id == package
            )
            self.assertEqual(len(move_line), 1)
            self.assertEqual(move_line.location_dest_id, location)
            self.assertEqual(move_line.owner_id, pallet.owner_id)
            self.assertEqual(move_line.lot_id.name or False, lot_name)
            quant = self.env["stock.quant"].search([("package_id", "=", pallet.package_id.id)])
            self.assertRecordValues(
                quant,
                [
                    {
                        "location_id": location.id,
                        "product_id": pallet.product_id.id,
                        "owner_id": pallet.owner_id.id,
                        "lot_id": pallet.lot_id.id,
                        "quantity": float(pallet.carton_qty),
                        # The stock entered on its real date, not on the import.
                        "in_date": pallet.reception_datetime,
                    }
                ],
            )

    def test_import_record_keeps_who_when_the_file_and_the_pallets(self):
        record = self._confirmed()
        self.assertEqual(record.user_id, self.manager)
        self.assertEqual(record.confirmed_by_id, self.manager)
        self.assertTrue(record.import_datetime)
        self.assertTrue(record.confirmed_datetime)
        self.assertEqual(record.filename, "stock_initial.xlsx")
        self.assertTrue(record.file.content.startswith(b"PK"), "the original workbook")
        self.assertEqual(record.pallet_count, 2)
        action = record.action_open_pallets()
        self.assertEqual(
            self.env["wms.pallet"].search(action["domain"]), record.pallet_ids
        )

    def test_no_reception_and_no_label_at_confirmation(self):
        pickings_before = self.env["stock.picking"].search_count([])
        record = self._import([HEADER, self._row()])
        self.assertNotIsInstance(record.action_confirm(), dict, "confirmation prints nothing")
        self.assertEqual(self.env["stock.picking"].search_count([]), pickings_before)
        self.assertFalse(record.pallet_ids.picking_id, "no reception behind the pallet")

    def test_labels_print_on_demand_in_storage_order(self):
        record = self._confirmed()
        packages = record.pallet_ids.package_id
        action = record.with_user(self.manager).action_print_labels()
        self.assertEqual(action["type"], "ir.actions.report")
        self.assertEqual(action["report_name"], self.report.report_name)
        depth_order = self.env["wms.package.label.print.wizard"]._depth_ordered_ids(packages)
        self.assertEqual(action["context"]["active_ids"], depth_order)
        html, _report_type = self.report.with_user(self.manager)._render_qweb_html(
            self.report.report_name, packages.ids
        )
        html = html.decode() if isinstance(html, bytes) else html
        for pallet in record.pallet_ids:
            self.assertIn(pallet.name, html)

    def test_labels_cannot_print_before_confirmation(self):
        record = self._import([HEADER, self._row()])
        with self.assertRaises(UserError):
            record.action_print_labels()

    def test_storage_is_billed_from_the_entry_date(self):
        record = self._confirmed()
        first, second = self._pallet(record, 1), self._pallet(record, 2)
        contract = self.env["contract.contract"].create(
            {"name": "Reprise", "partner_id": self.owner.id}
        )
        other_contract = self.env["contract.contract"].create(
            {"name": "Reprise 2", "partner_id": self.owner_by_name.id}
        )
        Basis = self.env["wms.billing.stock.basis"]
        september = Basis._wms_measure_period(contract, date(2026, 9, 1), date(2026, 9, 30))
        self.assertEqual(september.pallet_id, first)
        self.assertEqual(september.reason, "receipt", "entered on 10 September")
        august = Basis._wms_measure_period(other_contract, date(2026, 8, 1), date(2026, 8, 31))
        self.assertEqual(august.pallet_id, second)
        self.assertEqual(august.reason, "receipt", "entered on 15 August")
        september = Basis._wms_measure_period(
            other_contract, date(2026, 9, 1), date(2026, 9, 30)
        )
        self.assertEqual(september.pallet_id, second)
        self.assertEqual(september.reason, "initial", "in stock since August")
        july = Basis._wms_measure_period(other_contract, date(2026, 7, 1), date(2026, 7, 31))
        self.assertFalse(july, "nothing is billed before the entry date")

    def test_insurance_is_never_billed_for_an_imported_pallet(self):
        record = self._confirmed()
        pallets = record.pallet_ids
        self.assertEqual(pallets.mapped("risk_coverage_invoiced"), [True, True])
        self.assertFalse(pallets.risk_coverage_invoice_line_id)
        service = self.env["product.product"].create(
            {"name": "Couverture reprise", "type": "service"}
        )
        # A contract billing risk coverage has a positive rate.
        contract = self.env["contract.contract"].create(
            {
                "name": "Reprise",
                "partner_id": self.owner.id,
                "wms_risk_coverage_rate": 1.0,
            }
        )
        insurance = self.env["contract.line"].create(
            {
                "contract_id": contract.id,
                "product_id": service.id,
                "name": "Couverture du risque",
                "qty_type": "wms_insurance",
                "quantity": 1.0,
                "price_unit": 1.0,
                "recurring_rule_type": "monthly",
                "recurring_interval": 1,
                "date_start": date(2026, 9, 1),
            }
        )
        # The month of the entry date bills no insurance for the pallet.
        billed = insurance._qty_insurance(
            self.env["wms.tariff.config"], date(2026, 9, 1), date(2026, 9, 30)
        )
        self.assertEqual(billed, 0.0)

    def test_failure_while_creating_rolls_everything_back(self):
        record = self._import(
            [HEADER, self._row(), self._row(location="ISP02", lot="LOT-2")]
        )
        lots_before = self.env["stock.lot"].search_count([])
        packages_before = self.env["stock.package"].search_count([])
        with patch.object(
            type(record),
            "_wms_store_pallets",
            side_effect=UserError("Simulated failure after the stock moves"),
        ):
            # No assertRaises: its savepoint would roll back by itself and
            # prove nothing about the import.
            stopped = False
            try:
                record.action_confirm()
            except UserError:
                stopped = True
            self.assertTrue(stopped, "the simulated failure did not stop the confirmation")
        self.assertFalse(self.env["wms.pallet"].search([("owner_id", "=", self.owner.id)]))
        self.assertFalse(self.env["stock.move"].search([("reference", "=", record.name)]))
        self.assertFalse(
            self.env["stock.quant"].search(
                [("location_id", "in", (self.bin_1 | self.bin_2).ids)]
            )
        )
        self.assertEqual(self.env["stock.lot"].search_count([]), lots_before)
        self.assertEqual(self.env["stock.package"].search_count([]), packages_before)
        self.assertEqual(record.state, "analyzed")
        self.assertEqual(set(record.line_ids.mapped("state")), {"valid"})
        self.assertFalse(record.line_ids.pallet_id)

    def test_confirming_twice_is_refused(self):
        record = self._import([HEADER, self._row()])
        record.action_confirm()
        with self.assertRaises(UserError):
            record.action_confirm()
        self.assertEqual(len(record.pallet_ids), 1)

    def test_a_stock_user_is_refused(self):
        stock_user = self.env["res.users"].create(
            {
                "name": "Magasinier reprise",
                "login": "initial_stock_user",
                "group_ids": [Command.set([self.env.ref("stock.group_stock_user").id])],
            }
        )
        with self.assertRaises(AccessError):
            self._import([HEADER, self._row()], user=stock_user)
        record = self._import([HEADER, self._row()])
        with self.assertRaises(AccessError):
            record.with_user(stock_user).action_confirm()
        with self.assertRaises(AccessError):
            record.with_user(stock_user).read(["state"])
        self.assertEqual(record.state, "analyzed")
        self.assertFalse(record.pallet_ids)
