# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""TASK-082 — Import du listing de sortie et rapport de rejets.

Couvre FLOW-088 (l'import rend compte de tout), INV-127 (aucune ligne ne peut
porter sur le stock d'un autre client) et INV-128 (aucune ligne ignorée en
silence), plus les cas limites du contrat : fichier vide, fichier illisible,
article inconnu, unité inexploitable, lot indisponible, doublon, quantité
partielle.
"""

import base64
import csv
import io
from datetime import date

from odoo.exceptions import AccessError, UserError

from .common import HEADER, OutboundRequestCase, make_xlsx


class TestOutboundImport(OutboundRequestCase):
    # ------------------------------------------------------------------
    # FLOW-088 — 20 lignes, 14 retenues, 6 rapportées avec leur motif
    # ------------------------------------------------------------------
    def test_flow_088_report_accounts_for_every_row(self):
        request = self._make_request()
        self._import(request, self.flow_088_rows())

        self.assertEqual(request.read_row_count, 20)
        self.assertEqual(request.accepted_count, 14)
        self.assertEqual(request.rejected_count, 6)
        self.assertEqual(request.unknown_product_count, 3)
        self.assertEqual(request.duplicate_count, 2)
        self.assertEqual(request.unavailable_count, 1)
        self.assertEqual(len(request.line_ids), 20)

        rejected = request.line_ids.filtered(lambda line: line.state == "rejected")
        self.assertEqual(len(rejected), 6)
        # INV-128 : chaque rejet nomme sa ligne et son motif.
        for line in rejected:
            self.assertTrue(line.sequence)
            self.assertTrue(line.rejection_reason)
        report = request.import_report
        for line in rejected:
            self.assertIn("#%d" % line.sequence, report)

    def test_report_survives_an_import_without_any_rejection(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-OK", "PA-082", "Article A 082", 4, "carton", "", "", ""]
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 1)
        self.assertEqual(request.rejected_count, 0)
        self.assertIn("1", request.import_report)

    # ------------------------------------------------------------------
    # Cas limites
    # ------------------------------------------------------------------
    def test_empty_file_reports_zero_rows(self):
        request = self._make_request()
        self._import(request, [])
        self.assertEqual(request.read_row_count, 0)
        self.assertEqual(request.accepted_count, 0)
        self.assertEqual(request.rejected_count, 0)
        self.assertEqual(request.state, "draft")
        self.assertIn("0", request.import_report)

    def test_header_only_file_reports_zero_rows(self):
        request = self._make_request()
        self._import(request, [list(HEADER)])
        self.assertEqual(request.read_row_count, 0)
        self.assertFalse(request.line_ids)

    def test_malformed_file_is_refused_with_a_message(self):
        request = self._make_request()
        garbage = base64.b64encode(b"this is not a workbook at all")
        with self.assertRaises(UserError):
            self._import(request, [], raw=garbage)
        # Aucun effet partiel : la demande reste vierge.
        self.assertFalse(request.line_ids)
        self.assertEqual(request.state, "draft")

    def test_unsupported_extension_is_refused(self):
        request = self._make_request()
        with self.assertRaises(UserError):
            self._import(request, [list(HEADER)], filename="listing.pdf")

    def test_unrecognised_headers_are_refused(self):
        request = self._make_request()
        rows = [["colonne 1", "colonne 2"], ["a", "b"]]
        with self.assertRaises(UserError):
            self._import(request, rows)
        self.assertFalse(request.line_ids)

    def test_unknown_product_is_rejected_and_others_pass(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-1", "ZZ-999", "Fantôme", 2, "carton", "", "", ""],
            ["REF-2", "PA-082", "Article A 082", 2, "carton", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 1)
        self.assertEqual(request.unknown_product_count, 1)
        rejected = request.line_ids.filtered(lambda line: line.state == "rejected")
        self.assertTrue(rejected.rejection_reason.startswith("unknown_product:"))
        self.assertIn("ZZ-999", rejected.rejection_reason)

    def test_unresolvable_unit_is_rejected_never_coerced(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-1", "PA-082", "Article A 082", 2, "kg", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 0)
        self.assertEqual(request.invalid_unit_count, 1)
        self.assertIn("kg", request.line_ids.rejection_reason)

    def test_non_numeric_quantity_is_rejected(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-1", "PA-082", "Article A 082", "beaucoup", "carton", "", "", ""],
            ["REF-2", "PA-082", "Article A 082", -3, "carton", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 0)
        self.assertEqual(request.missing_data_count, 2)

    def test_owner_mismatch_row_is_rejected(self):
        """INV-127 : le propriétaire n'est jamais inféré depuis le fichier."""
        request = self._make_request(owner=self.alpha)
        rows = [list(HEADER)] + [
            [self.gamma.name, "PA-082", "Article A 082", 2, "carton", "", "", ""],
            ["REF-OK", "PA-082", "Article A 082", 2, "carton", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.owner_mismatch_count, 1)
        self.assertEqual(request.accepted_count, 1)
        rejected = request.line_ids.filtered(lambda line: line.state == "rejected")
        self.assertIn(self.gamma.name, rejected.rejection_reason)

    def test_own_client_name_in_the_file_is_accepted(self):
        request = self._make_request(owner=self.alpha)
        rows = [list(HEADER)] + [
            [self.alpha.name, "PA-082", "Article A 082", 2, "carton", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 1)

    def test_duplicate_row_creates_a_single_accepted_line(self):
        request = self._make_request()
        row = ["REF-D", "PA-082", "Article A 082", 2, "carton", "", "L1", ""]
        rows = [list(HEADER), list(row), list(row)]
        lot = self.env["stock.lot"].create(
            {"name": "L1", "product_id": self.product_a.id}
        )
        self.alpha_pallets_a[0].lot_line_ids.lot_id = lot.id
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 1)
        self.assertEqual(request.duplicate_count, 1)

    def test_same_article_and_lot_under_another_client_ref_is_a_duplicate(self):
        """Décision du 2026-09-24 : la référence client ne distingue plus deux lignes."""
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-1", "PA-082", "Article A 082", 2, "carton", "", "", ""],
            ["REF-2", "PA-082", "Article A 082", 3, "carton", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.read_row_count, 2)
        self.assertEqual(request.accepted_count, 1)
        self.assertEqual(request.duplicate_count, 1)
        rejected = request.line_ids.filtered(lambda line: line.state == "rejected")
        self.assertEqual(rejected.client_ref, "REF-2")
        self.assertIn("merge the two quantities", rejected.rejection_reason)

    def test_partial_quantity_is_created_and_flagged(self):
        """Quantité demandée > disponible : ligne créée au disponible."""
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-P", "PA-082", "Article A 082", 500, "carton", "", "", ""],
        ]
        self._import(request, rows)
        line = request.line_ids
        self.assertEqual(line.state, "accepted")
        self.assertTrue(line.is_partial)
        self.assertEqual(line.quantity_requested, 500)
        self.assertEqual(line.quantity, 200)
        self.assertEqual(request.partial_count, 1)

    def test_unavailable_quantity_is_rejected(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-U", "PB-082", "Article B 082", 3, "carton", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 0)
        self.assertEqual(request.unavailable_count, 1)

    def test_availability_is_consumed_across_lines_of_the_same_file(self):
        """Deux lignes ne peuvent pas promettre deux fois le même carton.

        La seconde ligne porte un lot (présent sur les quatre palettes
        d'Alpha) : deux lignes sans lot du même article seraient un doublon
        (décision du 2026-09-24). Le lot seul en offre 200 ; l'article, 50
        après la première ligne — c'est bien l'engagement qui borne.
        """
        lot = self.env["stock.lot"].create(
            {"name": "L-ALL", "product_id": self.product_a.id}
        )
        for pallet in self.alpha_pallets_a:
            pallet.lot_line_ids.lot_id = lot.id
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-1", "PA-082", "Article A 082", 150, "carton", "", "", ""],
            ["REF-2", "PA-082", "Article A 082", 150, "carton", "", "L-ALL", ""],
        ]
        self._import(request, rows)
        self.assertEqual(
            sum(
                request.line_ids.filtered(
                    lambda line: line.state == "accepted"
                ).mapped("quantity")
            ),
            200,
        )

    def test_unknown_lot_is_rejected(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-L", "PA-082", "Article A 082", 2, "carton", "", "LOT-ABSENT", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 0)
        self.assertEqual(request.unavailable_count, 1)
        self.assertIn("LOT-ABSENT", request.line_ids.rejection_reason)

    def test_lot_owned_by_another_client_is_rejected(self):
        """INV-127 : un lot que seul Gamma détient n'est jamais servi à Alpha."""
        lot = self.env["stock.lot"].create(
            {"name": "LOT-GAMMA", "product_id": self.product_shared.id}
        )
        self._make_pallet(
            self.product_shared,
            20,
            owner=self.gamma,
            expiry_date=date(2026, 12, 1),
            lot=lot,
            name="G1",
        )
        request = self._make_request(owner=self.alpha)
        rows = [list(HEADER)] + [
            ["REF-G", "PS-082", "Article Partagé 082", 2, "carton", "", "LOT-GAMMA", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.accepted_count, 0)
        self.assertEqual(request.unavailable_count, 1)

    def test_blank_rows_are_counted_never_silently_dropped(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-1", "PA-082", "Article A 082", 2, "carton", "", "", ""],
            ["", "", "", "", "", "", "", ""],
        ]
        self._import(request, rows)
        self.assertEqual(request.blank_row_count, 1)
        self.assertEqual(request.accepted_count, 1)

    # ------------------------------------------------------------------
    # Frontière d'écriture
    # ------------------------------------------------------------------
    def test_reimport_into_a_populated_request_is_refused(self):
        request = self._make_request()
        rows = [list(HEADER)] + [
            ["REF-1", "PA-082", "Article A 082", 2, "carton", "", "", ""],
        ]
        self._import(request, rows)
        with self.assertRaises(UserError):
            self._import(request, rows)

    def test_lines_cannot_be_created_outside_the_import(self):
        request = self._make_request()
        with self.assertRaises(AccessError):
            self.env["wms.outbound.request.line"].create(
                {
                    "request_id": request.id,
                    "product_id": self.product_a.id,
                    "quantity": 10,
                }
            )

    def test_state_cannot_be_forced_from_a_client_call(self):
        request = self._make_request()
        with self.assertRaises(AccessError):
            request.write({"state": "done"})

    def test_csv_listing_is_accepted(self):
        request = self._make_request()
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(HEADER)
        writer.writerow(["REF-1", "PA-082", "Article A 082", 2, "carton", "", "", ""])
        content = base64.b64encode(buffer.getvalue().encode("utf-8"))
        self._import(request, [], filename="listing.csv", raw=content)
        self.assertEqual(request.accepted_count, 1)

    def test_makefile_helper_is_deterministic(self):
        """Garde-fou du fixture : le classeur de référence a bien 21 lignes."""
        rows = self.flow_088_rows()
        self.assertEqual(len(rows), 21)
        self.assertTrue(make_xlsx(rows))
