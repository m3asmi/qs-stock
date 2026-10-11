# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import base64
from datetime import date

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import InitialStockCase, make_csv

# The columns the form hint names, in French (i18n/fr.po).
HINT_HEADER = [
    "Client",
    "Article",
    "Emplacement",
    "Cartons",
    "Quantité",
    "Date d'entrée",
    "Lot",
    "DLC",
    "Valeur déclarée",
    "Référence palette du client",
]
ROW = ["CLI-IS-1", "ART-IS-1", "ISP01", "12", "12", "10/09/2026", "LOT-SC", "30/06/2027",
       "1500", "CP-SC"]


@tagged("post_install", "-at_install")
class TestInitialStockHeaders(InitialStockCase):
    """Headers as an operator types them, CSV as a French Excel exports it."""

    def _model(self):
        return self.env["wms.initial.stock.import"]

    def test_every_header_of_the_form_hint_is_recognised(self):
        self.assertEqual(
            self._model()._wms_column_map(HINT_HEADER),
            {
                "owner_ref": 0,
                "product_ref": 1,
                "location_ref": 2,
                "carton_qty": 3,
                "quantity": 4,
                "entry_date": 5,
                "lot_name": 6,
                "expiry_date": 7,
                "declared_value": 8,
                "client_pallet_ref": 9,
            },
        )

    def test_accent_case_and_apostrophe_variants_are_recognised(self):
        expected = {
            "Référence palette du client": "client_pallet_ref",
            "REFERENCE PALETTE DU CLIENT": "client_pallet_ref",
            "Référence palette": "client_pallet_ref",
            "Date d’entrée": "entry_date",
            " date_d'entree ": "entry_date",
            "Date-d’Entree": "entry_date",
            "Quantite": "quantity",
        }
        for header, column in expected.items():
            with self.subTest(header=header):
                self.assertEqual(self._model()._wms_column_map([header]), {column: 0})

    def test_an_unknown_header_stays_ignored(self):
        self.assertEqual(self._model()._wms_column_map(["Couleur", "Client"]), {"owner_ref": 1})

    def test_a_semicolon_csv_is_analysed_like_a_comma_csv(self):
        rows = [HINT_HEADER, ROW]
        comma = base64.b64decode(make_csv(rows))
        semicolon = base64.b64decode(make_csv(rows, delimiter=";"))
        self.assertEqual(
            self._model()._wms_read_file(semicolon, "csv"),
            self._model()._wms_read_file(comma, "csv"),
        )
        record = self._model().with_user(self.manager).create(
            {"file": make_csv(rows, delimiter=";"), "filename": "stock.csv"}
        )
        record.action_analyze()
        line = self._line(record, 1)
        self.assertEqual(line.state, "valid", line.rejection_reason)
        self.assertEqual(line.entry_date, date(2026, 9, 10))
        self.assertEqual(line.expiry_date, date(2027, 6, 30))
        self.assertEqual(line.declared_value, 1500.0)
        self.assertEqual(line.client_pallet_ref, "CP-SC")

    def test_a_semicolon_csv_missing_a_required_column_is_refused(self):
        header = [title for title in HINT_HEADER if title != "Emplacement"] + ["Couleur"]
        row = [value for value in ROW if value != "ISP01"] + ["rouge"]
        record = self._model().with_user(self.manager).create(
            {"file": make_csv([header, row], delimiter=";"), "filename": "stock.csv"}
        )
        with self.assertRaisesRegex(UserError, "The file has no column for: Location"):
            record.action_analyze()
        self.assertEqual(record.state, "draft")
        self.assertFalse(record.line_ids)
