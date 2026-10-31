# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import base64

from odoo.tests.common import tagged

from ..wizards.wms_reception_listing_import import _HEADER_ALIASES, normalize_header
from .common import ReceptionListingCase, make_csv


@tagged("post_install", "-at_install")
class TestImportHeaders(ReceptionListingCase):
    """Headers as an operator types them, CSV as a French Excel exports it."""

    def _wizard(self):
        return self.env["wms.reception.listing.import"]

    def test_normalisation_ignores_case_accents_separators_and_apostrophes(self):
        self.assertEqual(
            normalize_header(" Référence_palette-Client "), "reference palette client"
        )
        self.assertEqual(normalize_header("Date d’Entrée"), normalize_header("date d'entree"))
        # The apostrophe is a separator like the others, not a character to match.
        self.assertEqual(normalize_header("date d'entrée"), "date d entree")
        self.assertEqual(normalize_header("Date d’ Entrée"), normalize_header("date_d_entree"))
        self.assertEqual(normalize_header(None), "")

    def test_header_variants_map_like_their_alias(self):
        column_map = self._wizard()._build_column_map(
            ["Référence palette", "QUANTITÉ", " Code_Article ", "Désignation", "Valeur Déclarée"]
        )
        self.assertEqual(
            column_map,
            {
                "pallet_ref": 0,
                "quantity": 1,
                "product_ref": 2,
                "product_name": 3,
                "declared_value": 4,
            },
        )

    def test_every_alias_still_maps_to_its_column(self):
        wizard = self._wizard()
        for field, aliases in _HEADER_ALIASES.items():
            for alias in aliases:
                with self.subTest(alias=alias):
                    self.assertEqual(wizard._build_column_map([alias]), {field: 0})

    def test_an_unknown_header_stays_ignored(self):
        self.assertEqual(
            self._wizard()._build_column_map(["Couleur", "client_ref"]), {"client_ref": 1}
        )

    def test_the_separator_is_decided_by_the_header_line(self):
        wizard = self._wizard()
        self.assertEqual(wizard._csv_delimiter(b"a;b;c,d\n1,2,3,4,5\n"), ";")
        self.assertEqual(wizard._csv_delimiter(b"a,b,c;d\n1;2;3;4;5\n"), ",")
        self.assertEqual(wizard._csv_delimiter(b"a,b;c\n"), ",")
        self.assertEqual(wizard._csv_delimiter(b"client_ref"), ",")
        # Rows ending with CR alone: only the header line is counted.
        self.assertEqual(wizard._csv_delimiter(b"a;b;c\r1,2,3,4,5,6\r7,8,9,10\r"), ";")
        self.assertEqual(wizard._csv_delimiter(b"a;b;c\r\n1,2,3,4,5,6\r\n"), ";")

    def test_a_semicolon_csv_is_read_like_a_comma_csv(self):
        rows = [
            ["client_ref", "product_ref", "designation", "quantity", "lot"],
            ["C-SEMI", "PA-001", "Produit A, carton; rouge", "3", "LOT-SEMI"],
        ]
        comma = base64.b64decode(make_csv(rows))
        semicolon = base64.b64decode(make_csv(rows, delimiter=";"))
        self.assertEqual(
            list(self._wizard()._read_csv(semicolon)), list(self._wizard()._read_csv(comma))
        )
        listing = self._import(make_csv(rows, delimiter=";"), "semicolon.csv")
        self.assertEqual(listing.valid_count, 1)
        line = listing.line_ids
        self.assertEqual(line.client_ref, "C-SEMI")
        self.assertEqual(line.product_id, self.product_a)
        self.assertEqual(line.quantity, 3)
