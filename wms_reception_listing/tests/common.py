# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import base64
import csv
import io
from datetime import date

from openpyxl import Workbook

from odoo.tests.common import TransactionCase


def make_xlsx(rows):
    """Build an in-memory XLSX workbook without formulas, base64 as a str.

    Odoo 20 binary fields refuse bytes: a base64 str is what RPC sends.
    """
    workbook = Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode()


def make_csv(rows, delimiter=","):
    """Build an in-memory UTF-8 CSV file, base64 as a str (see make_xlsx)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter)
    for row in rows:
        writer.writerow(row)
    return base64.b64encode(buffer.getvalue().encode("utf-8")).decode()


def make_flow_034_rows():
    """Build the 100-row FLOW-034 import fixture."""
    header = [
        "client_ref", "product_ref", "designation", "quantity",
        "pallet_ref", "cartons/palette", "lot", "dlc",
    ]
    rows = [header]
    for index in range(85):
        rows.append([
            "CLI-%03d" % index, "PA-001", "Produit A", 10,
            "PAL-%03d" % index, 10, "LOT-%03d" % index, date(2027, 1, 1),
        ])
    for index in range(85, 95):
        rows.append([
            "CLI-%03d" % index, "PA-001", "Produit A", 10,
            "PAL-%03d" % index, 10, "LOT-%03d" % index, "",
        ])
    rows.extend([
        ["CLI-X", "", "Produit A", 10, "PAL-X", 10, "LOT-X", ""]
        for _ in range(3)
    ])
    rows.extend([
        ["CLI-000", "PA-001", "Produit A", 10, "PAL-000", 10, "LOT-000", date(2027, 1, 1)],
        ["CLI-001", "PA-001", "Produit A", 10, "PAL-001", 10, "LOT-001", date(2027, 1, 1)],
    ])
    return rows


class ReceptionListingCase(TransactionCase):
    """Shared reception-listing fixture and import helpers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env["res.partner"].create({"name": "Client Test"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Test Cat", "code": "TEST_CAT"}
        )
        cls.product_a = cls.env["product.product"].create({
            "name": "Produit A",
            "default_code": "PA-001",
            "is_storable": True,
            "wms_zone_category_id": cls.category.id,
        })
        cls.product_b = cls.env["product.product"].create({
            "name": "Produit B",
            "default_code": "PB-002",
            "is_storable": True,
            "wms_zone_category_id": cls.category.id,
        })
        cls._config_params = {}

    def setUp(self):
        super().setUp()
        self._set_param("wms_reception_listing.max_bytes", 5 * 1024 * 1024)
        self._set_param("wms_reception_listing.max_lines", 10_000)

    def tearDown(self):
        for key, value in self._config_params.items():
            # Configuration parameters require administrative access in tests.
            self.env["ir.config_parameter"].sudo().set_str(key, value)
        super().tearDown()

    def _set_param(self, key, value):
        # Configuration parameters require administrative access in tests.
        current = self.env["ir.config_parameter"].sudo().get_str(key)
        if current is not None and key not in self._config_params:
            self._config_params[key] = current
        # Configuration parameters require administrative access in tests.
        self.env["ir.config_parameter"].sudo().set_str(key, str(value))

    def _import(self, file_b64, filename, owner=None, company=None):
        if isinstance(file_b64, bytes):
            # Odoo 20 binary fields refuse bytes: send base64 as a str, like RPC.
            file_b64 = file_b64.decode()
        company = company or self.env.company
        wizard = self.env["wms.reception.listing.import"].with_company(company).create({
            "owner_id": (owner or self.owner).id,
            "file": file_b64,
            "filename": filename,
            "company_id": company.id,
        })
        wizard.action_import()
        return wizard.listing_id
