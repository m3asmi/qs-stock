# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""What only the import's own steps may set, on the import and on its lines."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from ..models.security import with_server_step
from .common import HEADER, InitialStockCase, make_xlsx


@tagged("post_install", "-at_install")
class TestInitialStockServerValues(InitialStockCase):
    def _new_import(self, rows, **vals):
        return (
            self.env["wms.initial.stock.import"]
            .with_user(self.manager)
            .create(dict(vals, file=make_xlsx(rows), filename="stock_initial.xlsx"))
        )

    def test_context_defaults_cannot_set_the_trace_or_the_state_of_an_import(self):
        other = self.env.ref("base.user_admin")
        before = fields.Datetime.now()
        record = (
            self.env["wms.initial.stock.import"]
            .with_user(self.manager)
            .with_context(
                default_user_id=other.id,
                default_import_datetime="2020-01-01 00:00:00",
                default_state="confirmed",
                default_confirmed_by_id=other.id,
                default_confirmed_datetime="2020-01-01 00:00:00",
            )
            .create({"file": make_xlsx([HEADER, self._row()]), "filename": "x.xlsx"})
        )
        self.assertRecordValues(
            record,
            [
                {
                    "user_id": self.manager.id,
                    "state": "draft",
                    "confirmed_by_id": False,
                    "confirmed_datetime": False,
                }
            ],
        )
        self.assertGreaterEqual(record.import_datetime, before)

    def test_context_defaults_cannot_set_the_server_values_of_a_line(self):
        forged = self.env["wms.pallet"].create(
            {
                "owner_id": self.owner.id,
                "product_id": self.lot_article.id,
                "dimension_id": self.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 5,
            }
        )
        record = self._new_import([HEADER, self._row(location="ISP02")])
        record.with_context(
            default_pallet_id=forged.id,
            default_state="imported",
            default_rejection_reason="forged",
        ).action_analyze()
        self.assertRecordValues(
            self._line(record, 1),
            [{"state": "valid", "pallet_id": False, "rejection_reason": False}],
        )
        self.assertFalse(record.pallet_ids)

    def test_context_defaults_do_not_reach_the_created_pallets(self):
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.company.id)], limit=1
        )
        reception = self.env["stock.picking"].create(
            {"picking_type_id": warehouse.in_type_id.id}
        )
        record = self._import([HEADER, self._row()])
        record.with_context(default_picking_id=reception.id).action_confirm()
        self.assertFalse(record.pallet_ids.picking_id, "an imported pallet has no reception")

    def test_the_trace_of_an_import_is_set_by_the_server(self):
        other = self.env.ref("base.user_admin")
        rows = [HEADER, self._row()]
        for vals in ({"import_datetime": "2020-01-01 00:00:00"}, {"user_id": other.id}):
            with self.assertRaises(UserError):
                self._new_import(rows, **vals)
        record = self._import(rows)
        for vals in ({"import_datetime": "2020-01-01 00:00:00"}, {"user_id": other.id}):
            with self.assertRaises(UserError):
                record.write(vals)
        self.assertEqual(record.user_id, self.manager)

    def test_an_entry_date_after_today_is_rejected_whatever_the_import_date(self):
        tomorrow = fields.Date.context_today(self.manager) + timedelta(days=1)
        record = self._new_import([HEADER, self._row(entry=tomorrow)])
        # Even dated later by its own steps, an import takes no future entry.
        with_server_step(record).write(
            {"import_datetime": fields.Datetime.now() + timedelta(days=10)}
        )
        record.action_analyze()
        self.assertRejected(record, 1, "inconsistent:", fields.Date.to_string(tomorrow))

    def test_lines_are_created_by_the_analysis_only(self):
        record = self._import([HEADER, self._row()])
        with self.assertRaises(UserError):
            self.env["wms.initial.stock.import.line"].with_user(self.manager).create(
                {"import_id": record.id, "sequence": 2, "owner_ref": "CLI-IS-1"}
            )
        self.assertEqual(len(record.line_ids), 1)

    def test_server_values_of_a_line_are_set_by_the_import_steps(self):
        record = self._import(
            [HEADER, self._row(), self._row(article="ART-NOPE", location="ISP02")]
        )
        other = self._import([HEADER, self._row(location="ISP03")])
        valid, rejected = self._line(record, 1), self._line(record, 2)
        for line, vals in (
            (valid, {"import_id": other.id}),
            (rejected, {"state": "valid"}),
            (rejected, {"rejection_reason": False}),
            (valid, {"product_id": self.plain_article.id}),
            (valid, {"sequence": 9}),
        ):
            with self.assertRaises(UserError):
                line.write(vals)
        self.assertEqual(rejected.state, "rejected")
        # The data of a rejected line stays correctable.
        rejected.write({"product_ref": "ART-IS-2"})
        record.action_requalify()
        self.assertEqual(rejected.state, "valid")

    def test_an_imported_line_cannot_change(self):
        record = self._import([HEADER, self._row()])
        record.action_confirm()
        line = self._line(record, 1)
        pallet = line.pallet_id
        for vals in ({"pallet_id": False}, {"state": "valid"}):
            with self.assertRaises(UserError):
                line.write(vals)
        self.assertEqual(record.pallet_ids, pallet)
