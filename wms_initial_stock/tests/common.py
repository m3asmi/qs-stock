# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import base64
import csv
import io
from datetime import date

from openpyxl import Workbook

from odoo.fields import Command
from odoo.tests import TransactionCase

HEADER = [
    "Client",
    "Article",
    "Lot",
    "DLC",
    "Emplacement",
    "Cartons",
    "Quantité",
    "Date d'entrée",
    "Valeur déclarée",
    "Ref palette",
]


def make_xlsx(rows):
    """An in-memory workbook, base64 as a str (Odoo 20 binaries refuse bytes)."""
    workbook = Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return base64.b64encode(buffer.getvalue()).decode()


def make_csv(rows, delimiter=","):
    """An in-memory UTF-8 CSV file, base64 as a str."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter)
    for row in rows:
        writer.writerow(row)
    return base64.b64encode(buffer.getvalue().encode("utf-8")).decode()


class InitialStockCase(TransactionCase):
    """A small warehouse, a client, articles, and the stock manager who imports."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Responsable reprise",
                "login": "initial_stock_manager",
                "group_ids": [Command.set([cls.env.ref("stock.group_stock_manager").id])],
            }
        )
        cls.owner = cls.env["res.partner"].create(
            {"name": "Client Reprise", "wms_client_code": "CLI-IS-1"}
        )
        cls.owner_by_name = cls.env["res.partner"].create({"name": "Client Sans Code"})
        # wms_onssa_ma, installed by a full run, refuses a storable article
        # without a category: every article here carries one.
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Reprise ambiant", "code": "IS_AMBIENT"}
        )
        cls.lot_article = cls._storable("Article suivi par lot", "ART-IS-1", tracking="lot")
        cls.plain_article = cls._storable("Article sans lot", "ART-IS-2")
        cls.dated_article = cls._storable(
            "Article à DLC", "ART-IS-3", tracking="lot", use_expiration_date=True
        )
        warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.stock_root = warehouse.lot_stock_id
        cls.zone = cls.env["stock.location"].create(
            {
                "name": "Chambre reprise",
                "location_id": cls.stock_root.id,
                "usage": "internal",
                "is_zone": True,
            }
        )
        cls.bin_1, cls.bin_2, cls.bin_3 = cls.env["stock.location"].create(
            [
                {
                    "name": "IS-P0%s" % index,
                    "barcode": "ISP0%s" % index,
                    "location_id": cls.zone.id,
                    "usage": "internal",
                }
                for index in (1, 2, 3)
            ]
        )
        cls.report = cls.env.ref("wms_package_label.action_report_package_pallet_label")

    @classmethod
    def _storable(cls, name, code, **extra):
        return cls.env["product.product"].create(
            {
                "name": name,
                "default_code": code,
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
                **extra,
            }
        )

    @classmethod
    def _bin(cls, code, parent, **extra):
        return cls.env["stock.location"].create(
            {
                "name": code,
                "barcode": code,
                "location_id": parent.id,
                "usage": "internal",
                **extra,
            }
        )

    def assertRejected(self, record, sequence, prefix, fragment):
        line = self._line(record, sequence)
        self.assertEqual(line.state, "rejected", "line %s" % sequence)
        self.assertTrue(
            line.rejection_reason.startswith(prefix),
            "line %s: %s" % (sequence, line.rejection_reason),
        )
        self.assertIn(fragment, line.rejection_reason, "line %s" % sequence)

    @staticmethod
    def _row(**values):
        """One file row; keyword names are the header without accents or spaces."""
        row = {
            "client": "CLI-IS-1",
            "article": "ART-IS-1",
            "lot": "LOT-1",
            "dlc": date(2027, 6, 30),
            "location": "ISP01",
            "cartons": 40,
            "quantity": 40,
            "entry": date(2026, 9, 10),
            "value": 12000,
            "pallet_ref": "",
        }
        row.update(values)
        return [
            row["client"],
            row["article"],
            row["lot"],
            row["dlc"],
            row["location"],
            row["cartons"],
            row["quantity"],
            row["entry"],
            row["value"],
            row["pallet_ref"],
        ]

    def _import(self, rows, filename="stock_initial.xlsx", user=None):
        """Load a file as the stock manager and analyse it."""
        content = make_csv(rows) if filename.endswith(".csv") else make_xlsx(rows)
        record = (
            self.env["wms.initial.stock.import"]
            .with_user(user or self.manager)
            .create({"file": content, "filename": filename})
        )
        record.action_analyze()
        return record

    def _line(self, record, sequence):
        return record.line_ids.filtered(lambda line: line.sequence == sequence)
