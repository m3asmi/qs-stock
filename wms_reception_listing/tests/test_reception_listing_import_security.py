# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import base64
import io
import zipfile

from openpyxl import Workbook

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import tagged

from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase, make_csv, make_flow_034_rows, make_xlsx


@tagged("post_install", "-at_install")
class TestReceptionListingImportSecurity(ReceptionListingCase):
    """Import limits and ORM/RPC security regressions."""

    def test_flow_034_partial_import_with_report(self):
        listing = self._import(make_xlsx(make_flow_034_rows()), "listing.xlsx")

        self.assertEqual(listing.state, "analyzed")
        self.assertEqual(listing.imported_count, 0)
        self.assertEqual(listing.valid_count, 95)
        self.assertEqual(listing.rejected_count, 5)
        self.assertEqual(listing.missing_data_count, 3)
        self.assertEqual(listing.duplicate_count, 2)
        self.assertEqual(listing.missing_dlc_count, 10)
        rejected_reasons = listing.line_ids.filtered(
            lambda line: line.state == "rejected"
        ).mapped("rejection_reason")
        self.assertTrue(
            any(reason and reason.startswith("duplicate:") for reason in rejected_reasons)
        )

    def test_oversize_file_rejected(self):
        self._set_param("wms_reception_listing.max_bytes", 256)
        rows = [["cli", "prod", "qty"]] + [
            ["CLI-%04d" % index, "PROD-%04d" % index, 999]
            for index in range(200)
        ]
        with self.assertRaises(UserError):
            self._import(make_csv(rows), "big.csv")

    def test_too_many_lines_rejected(self):
        self._set_param("wms_reception_listing.max_lines", 10)
        rows = [["cli", "prod", "qty"]] + [
            ["C%s" % index, "P%s" % index, 1] for index in range(50)
        ]
        with self.assertRaises(UserError):
            self._import(make_csv(rows), "many.csv")

    def test_unsafe_file_limits_are_clamped_for_base64_and_csv(self):
        self._set_param("wms_reception_listing.max_bytes", 10 ** 12)
        self._set_param("wms_reception_listing.max_lines", 10 ** 9)
        wizard = self.env["wms.reception.listing.import"].new()

        self.assertEqual(wizard._get_max_bytes(), 25 * 1024 * 1024)
        self.assertEqual(wizard._get_max_lines(), 10_000)
        encoded = base64.b64encode(b"A" * (wizard._get_max_bytes() + 1))
        with self.assertRaises(UserError):
            self._import(encoded, "unsafe.csv")

    def test_column_and_cell_limits_cannot_be_relaxed_by_configuration(self):
        self._set_param("wms_reception_listing.max_columns", 10 ** 9)
        self._set_param("wms_reception_listing.max_cell_chars", 10 ** 9)

        with self.assertRaises(UserError):
            self._import(make_csv([["client_ref"] + ["ignored"] * 50]), "columns.csv")
        with self.assertRaises(UserError):
            self._import(
                make_csv([["client_ref", "product_ref", "quantity"], ["C" * 4097, "PA-001", 1]]),
                "cell.csv",
            )

    def test_malformed_csv_returns_user_error_without_creating_listing(self):
        wizard = self.env["wms.reception.listing.import"].create({
            "owner_id": self.owner.id,
            "file": base64.b64encode(b'client_ref,product_ref,quantity\n"unterminated').decode(),
            "filename": "malformed.csv",
        })

        with self.assertRaises(UserError):
            wizard.action_import()

        self.assertEqual(wizard.state, "draft")
        self.assertFalse(wizard.listing_id)

    def test_unrecognized_xlsx_cell_value_is_quarantined_without_error(self):
        wizard = self.env["wms.reception.listing.import"].create({
            "owner_id": self.owner.id,
            "file": make_csv([["client"]]),
            "filename": "cells.csv",
        })
        listing = self.env["wms.reception.listing"].create({"owner_id": self.owner.id})

        wizard._qualify_rows(listing, iter([["", 42]]), {"client_ref": 0})

        self.assertEqual(listing.rejected_count, 1)

    def test_formula_not_evaluated(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(["client_ref", "product_ref", "quantity", "lot"])
        worksheet.append(["C-1", "PA-001", 10, "LOT-1"])
        worksheet.append(["C-2", "=PA-001", 5, "LOT-2"])
        buffer = io.BytesIO()
        workbook.save(buffer)

        listing = self._import(base64.b64encode(buffer.getvalue()), "formula.xlsx")

        self.assertIn(listing.state, ("analyzed",))

    def test_empty_file_rejected(self):
        with self.assertRaises(UserError):
            self._import(make_xlsx([]), "empty.xlsx")

    def test_no_known_header_rejected(self):
        with self.assertRaises(UserError):
            self._import(make_xlsx([["foo", "bar", "baz"], ["x", "y", "z"]]), "bad_header.xlsx")

    def test_listing_server_managed_create_values_are_rejected(self):
        listing_model = self.env["wms.reception.listing"]
        with self.assertRaises(AccessError):
            listing_model.create({"owner_id": self.owner.id, "state": "confirmed"})
        with self.assertRaises(AccessError):
            listing_model.create({"owner_id": self.owner.id, "picking_id": False})

        listing = listing_model.with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        ).create({"owner_id": self.owner.id, "state": "confirmed"})
        self.assertEqual(listing.state, "confirmed")

    def test_workflow_and_line_state_are_server_managed(self):
        listing = self._import(
            make_csv(
                [
                    ["client_ref", "product_ref", "quantity", "lot"],
                    ["C-SEC", "PA-001", 1, "LOT-SEC"],
                ]
            ),
            "security.csv",
        )
        line = listing.line_ids
        with self.assertRaises(AccessError):
            listing.write({"state": "confirmed"})
        with self.assertRaises(AccessError):
            line.write({"state": "imported"})
        with self.assertRaises(AccessError):
            self.env["wms.reception.listing.line"].create(
                {"listing_id": listing.id, "state": "valid"}
            )
        for forged_guard in (True, "SERVER_GUARD"):
            with self.assertRaises(AccessError):
                listing.with_context(
                    **{SERVER_GUARD_CONTEXT_KEY: forged_guard}
                ).write({"state": "confirmed"})

    def test_direct_create_of_oversized_raw_file_is_rejected(self):
        self._set_param("wms_reception_listing.max_bytes", 256)
        for payload in (b"A" * 1024, b"B" * 4096):
            with self.assertRaises(UserError):
                self.env["wms.reception.listing"].create({
                    "owner_id": self.owner.id,
                    "filename": "bypass.xlsx",
                    "raw_file": base64.b64encode(payload).decode(),
                })

    def test_direct_write_of_oversized_raw_file_is_rejected(self):
        self._set_param("wms_reception_listing.max_bytes", 256)
        listing = self.env["wms.reception.listing"].create({"owner_id": self.owner.id})

        with self.assertRaises(UserError):
            listing.write({"raw_file": base64.b64encode(b"A" * 1024).decode()})

    def test_direct_create_within_limit_is_accepted(self):
        listing = self.env["wms.reception.listing"].create({
            "owner_id": self.owner.id,
            "filename": "small.xlsx",
            "raw_file": base64.b64encode(b"tiny").decode(),
        })

        self.assertEqual(listing.filename, "small.xlsx")
        self.assertTrue(listing.raw_file)

    def test_invalid_base64_raw_file_is_rejected_on_direct_write(self):
        listing = self.env["wms.reception.listing"].create({"owner_id": self.owner.id})
        with self.assertRaises(UserError):
            listing.write({"raw_file": b"!!!not-base64!!!"})

    def test_xlsx_zip_bomb_metadata_is_rejected(self):
        self._set_param("wms_reception_listing.max_bytes", 20 * 1024)
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("xl/sharedStrings.xml", "A" * (1024 * 1024))
        with self.assertRaises(UserError):
            self._import(base64.b64encode(payload.getvalue()), "hostile.xlsx")
