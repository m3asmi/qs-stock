# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Movement filters and distinct pallet totals on the PDF only."""

import io
from datetime import date

import xlsxwriter
from lxml import html as lxml_html
from openpyxl import load_workbook

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from .common import wms_category_vals, wms_product_category_vals


@tagged("post_install", "-at_install", "wms_dashboard")
class TestMovementFiltersTotals(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.owner = env["res.partner"].create({"name": "Movement totals owner"})
        category = env["wms.zone.category"].create(
            wms_category_vals(env, "Movement totals zone", "TEST_MOVE_TOTAL")
        )
        cls.product_a, cls.product_b = env["product.product"].create(
            [
                {
                    "name": name,
                    "is_storable": True,
                    "tracking": "lot",
                    **wms_product_category_vals(env, category),
                }
                for name in ("Movement filter A", "Movement filter B")
            ]
        )
        cls.lot_a1, cls.lot_a2 = env["stock.lot"].create(
            [
                {"name": name, "product_id": cls.product_a.id}
                for name in ("MOVE-A1", "MOVE-A2")
            ]
        )
        cls.lot_b = env["stock.lot"].create(
            {"name": "MOVE-B", "product_id": cls.product_b.id}
        )
        cls.dimension = env.ref("wms_pallet.pallet_dimension_euro")
        cls.warehouse = env["stock.warehouse"].search(
            [("company_id", "=", env.company.id)], limit=1
        )
        cls.stock = cls.warehouse.lot_stock_id
        cls.customer = env.ref("stock.stock_location_customers")
        cls.supplier = env.ref("stock.stock_location_suppliers")
        cls.report = env["report.wms_dashboard.report_wms_dashboard_movement"]

    def _package(self, name, product):
        package = self.env["stock.package"].create({"name": name})
        self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": product.id,
                "carton_qty": 30,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
            }
        )
        return package

    def _line(self, code, product, lot, package=False, quantity=5, seed_quant=True):
        picking_type = {
            "incoming": self.warehouse.in_type_id,
            "outgoing": self.warehouse.out_type_id,
            "internal": self.warehouse.int_type_id,
        }[code]
        source, destination = {
            "incoming": (self.supplier, self.stock),
            "outgoing": (self.stock, self.customer),
            "internal": (
                self.stock,
                self.warehouse.wh_output_stock_loc_id or self.stock,
            ),
        }[code]
        if code != "incoming" and seed_quant:
            self.env["stock.quant"].create(
                {
                    "product_id": product.id,
                    "location_id": source.id,
                    "quantity": quantity,
                    "lot_id": lot.id,
                    "package_id": package.id if package else False,
                    "owner_id": self.owner.id,
                }
            )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "owner_id": self.owner.id,
            }
        )
        move = self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": product.id,
                "product_uom_qty": quantity,
                "uom_id": product.uom_id.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "date": "2026-08-15 10:00:00",
                "state": "done",
            }
        )
        return self.env["stock.move.line"].create(
            {
                "picking_id": picking.id,
                "move_id": move.id,
                "product_id": product.id,
                "uom_id": product.uom_id.id,
                "location_id": source.id,
                "location_dest_id": destination.id,
                "quantity": quantity,
                "lot_id": lot.id,
                "owner_id": self.owner.id,
                "package_id": package.id if code != "incoming" and package else False,
                "result_package_id": package.id if code == "incoming" and package else False,
            }
        )

    def _wizard(self, **extra):
        vals = {
            "owner_ids": [self.owner.id],
            "date_from": date(2026, 8, 1),
            "date_to": date(2026, 8, 31),
            "direction": "both",
        }
        vals.update(extra)
        return self.env["wms.dashboard.movement.wizard"].create(vals)

    def _pdf_text(self, wizard):
        html, _mime = self.env["ir.actions.report"]._render_qweb_html(
            "wms_dashboard.report_wms_dashboard_movement",
            wizard.ids,
            data=wizard._report_data(),
        )
        return lxml_html.fromstring(html).text_content()

    def _xlsx_sheet(self, wizard):
        stream = io.BytesIO()
        workbook = xlsxwriter.Workbook(stream, {"in_memory": True})
        self.report.generate_xlsx_report(workbook, wizard._report_data(), wizard)
        workbook.close()
        stream.seek(0)
        return load_workbook(stream, read_only=True).active

    def test_filters_apply_to_pdf_and_xlsx_but_leave_xlsx_columns(self):
        keep = self._line(
            "outgoing", self.product_a, self.lot_a1, self._package("FLT-A1", self.product_a)
        )
        same_product = self._line(
            "outgoing", self.product_a, self.lot_a2, self._package("FLT-A2", self.product_a)
        )
        self._line(
            "outgoing", self.product_b, self.lot_b, self._package("FLT-B", self.product_b)
        )
        product_only = self._wizard(product_id=self.product_a.id)
        lot_only = self._wizard(lot_id=self.lot_a1.id)
        self.assertEqual(
            set(self.report._get_move_lines(**self._query(product_only)).ids),
            {keep.id, same_product.id},
        )
        self.assertEqual(self.report._get_move_lines(**self._query(lot_only)), keep)
        wizard = self._wizard(product_id=self.product_a.id, lot_id=self.lot_a1.id)
        self.assertEqual(self.report._get_move_lines(**self._query(wizard)), keep)
        pdf = self._pdf_text(wizard)
        self.assertIn("Movement filter A", pdf)
        self.assertNotIn("Movement filter B", pdf)
        sheet = self._xlsx_sheet(wizard)
        self.assertEqual(
            [sheet.cell(3, col).value for col in range(1, 7)],
            ["Date", "Sens", "Référence", "Produit", "Quantité", "Destination"],
        )
        self.assertEqual(sheet.cell(4, 4).value, keep.product_id.display_name)
        self.assertIsNone(sheet.cell(5, 4).value)

    def _query(self, wizard):
        return {
            "owner_ids": wizard.owner_ids.ids,
            "date_from": wizard.date_from.isoformat(),
            "date_to": wizard.date_to.isoformat(),
            "direction": wizard.direction,
            "product_id": wizard.product_id.id,
            "lot_id": wizard.lot_id.id,
        }

    def test_unfiltered_lines_and_distinct_pallet_totals(self):
        outgoing = self._package("TOTAL-OUT", self.product_a)
        incoming_1 = self._package("TOTAL-IN-1", self.product_a)
        incoming_2 = self._package("TOTAL-IN-2", self.product_b)
        internal_package = self._package("TOTAL-INT", self.product_a)
        for lot, qty in ((self.lot_a1, 3), (self.lot_a2, 2)):
            self.env["stock.quant"].create(
                {
                    "product_id": self.product_a.id,
                    "location_id": self.stock.id,
                    "quantity": qty,
                    "lot_id": lot.id,
                    "package_id": outgoing.id,
                    "owner_id": self.owner.id,
                }
            )
        lines = (
            self._line("outgoing", self.product_a, self.lot_a1, outgoing, 3, seed_quant=False)
            | self._line("outgoing", self.product_a, self.lot_a2, outgoing, 2, seed_quant=False)
            | self._line("incoming", self.product_a, self.lot_a1, incoming_1)
            | self._line("incoming", self.product_b, self.lot_b, incoming_2)
            | self._line("internal", self.product_a, self.lot_a1, internal_package)
        )
        package_less = self._line("outgoing", self.product_a, self.lot_a1)
        self.assertEqual(self.report._pallet_totals(package_less), (0, 0))
        self.assertEqual(self.report._pallet_totals(lines | package_less), (2, 1))
        wizard = self._wizard()
        selected = self.report._get_move_lines(**self._query(wizard))
        self.assertEqual(set(selected.ids), set(lines.ids))
        self.assertNotIn(package_less, selected)
        values = self.report._get_report_values(wizard.ids, data=wizard._report_data())
        self.assertEqual((values["pallets_in"], values["pallets_out"]), (2, 1))
        pdf = self._pdf_text(wizard)
        self.assertIn("Palettes entrées", pdf)
        self.assertIn("Palettes sorties", pdf)

    def test_empty_filter_renders_zero_totals_and_no_xlsx_total_row(self):
        wizard = self._wizard(product_id=self.product_b.id)
        values = self.report._get_report_values(wizard.ids, data=wizard._report_data())
        self.assertFalse(values["docs"])
        self.assertEqual((values["pallets_in"], values["pallets_out"]), (0, 0))
        self.assertIn("Aucun mouvement", self._pdf_text(wizard))
        sheet = self._xlsx_sheet(wizard)
        self.assertIn("Aucun mouvement", sheet.cell(4, 1).value)
        self.assertIsNone(sheet.cell(5, 1).value)

    def test_zero_quantity_corrections_do_not_count_pallets(self):
        incoming_package = self._package("ZERO-IN", self.product_a)
        outgoing_package = self._package("ZERO-OUT", self.product_a)
        zero_in = self._line("incoming", self.product_a, self.lot_a1, incoming_package)
        kept_in = self._line("incoming", self.product_a, self.lot_a2, incoming_package)
        zero_out = self._line("outgoing", self.product_a, self.lot_a1, outgoing_package)
        kept_out = self._line("outgoing", self.product_a, self.lot_a2, outgoing_package)
        (zero_in | zero_out).write({"quantity": 0})
        self.assertTrue(zero_in.uom_id.is_zero(zero_in.quantity))
        self.assertTrue(zero_out.uom_id.is_zero(zero_out.quantity))
        self.assertEqual(self.report._pallet_totals(zero_in | zero_out), (0, 0))
        self.assertEqual(
            self.report._pallet_totals(zero_in | kept_in | zero_out | kept_out),
            (1, 1),
        )
        zero_wizard = self._wizard(lot_id=self.lot_a1.id)
        zero_values = self.report._get_report_values(
            zero_wizard.ids, data=zero_wizard._report_data()
        )
        self.assertEqual(set(zero_values["docs"].ids), {zero_in.id, zero_out.id})
        self.assertEqual(
            (zero_values["pallets_in"], zero_values["pallets_out"]), (0, 0)
        )
        sheet = self._xlsx_sheet(zero_wizard)
        self.assertEqual([sheet.cell(row, 5).value for row in (4, 5)], [0, 0])
        kept_wizard = self._wizard(lot_id=self.lot_a2.id)
        kept_values = self.report._get_report_values(
            kept_wizard.ids, data=kept_wizard._report_data()
        )
        self.assertEqual(
            (kept_values["pallets_in"], kept_values["pallets_out"]), (1, 1)
        )
