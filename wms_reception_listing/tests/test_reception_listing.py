# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
import math
from datetime import date

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import tagged

from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase, make_csv as _make_csv, make_xlsx as _make_xlsx


@tagged("post_install", "-at_install")
class TestReceptionListing(ReceptionListingCase):
    """Import tolérant du Listing client."""

    # ------------------------------------------------------------------
    # INV-052 — DLC absente et lot absent : importés, jamais rejetés.
    # ------------------------------------------------------------------
    def test_missing_dlc_and_lot_never_reject(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["C-1", "PA-001", "Produit A", 5, "PAL-1", 5, "LOT-1", ""],
            ["C-2", "PA-001", "Produit A", 5, "PAL-2", 5, "", date(2027, 6, 1)],
            ["C-3", "PA-001", "Produit A", 5, "PAL-3", 5, "", ""],
        ]
        listing = self._import(_make_xlsx(rows), "listing.xlsx")
        self.assertEqual(listing.rejected_count, 0)
        valid = listing.line_ids.filtered(lambda row: row.state == "valid")
        self.assertEqual(len(valid), 3)
        # 1re et 3e lignes : DLC absente. 2e et 3e : lot absent.
        dlc_missing = valid.filtered("missing_dlc")
        lot_missing = valid.filtered("missing_lot")
        self.assertEqual(len(dlc_missing), 2)
        self.assertEqual(len(lot_missing), 2)
        # Aucune ligne n'est rejetée (INV-052) — c'est la propriété testée.
        self.assertEqual(listing.missing_dlc_count, 2)
        self.assertEqual(listing.missing_lot_count, 2)

    # ------------------------------------------------------------------
    # INV-053 — chaque ligne sans référence palette est une palette.
    # ------------------------------------------------------------------
    def test_same_lot_and_client_reference_without_pallet_reference(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-DUP", "PA-001", "Produit A", 10, "", 10, "LOT-DUP",
             date(2027, 1, 1)],
            ["CLI-DUP", "PA-001", "Produit A", 10, "", 10, "LOT-DUP",
             date(2027, 1, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "listing.xlsx")
        self.assertEqual(listing.valid_count, 2)
        self.assertEqual(listing.duplicate_count, 0)
        listing.action_confirm()
        self.assertEqual(len(listing.line_ids.pallet_id), 2)

    def test_same_lot_and_pallet_reference_is_duplicate_in_file(self):
        header = ["client_ref", "product_ref", "quantity", "pallet_ref", "lot"]
        listing = self._import(_make_csv([
            header,
            ["CLI-DUP", "PA-001", 10, "PAL-DUP", "LOT-DUP"],
            ["CLI-DUP", "PA-001", 10, "PAL-DUP", "LOT-DUP"],
        ]), "listing.csv")
        self.assertEqual(listing.valid_count, 1)
        self.assertEqual(listing.duplicate_count, 1)

    # ------------------------------------------------------------------
    # INV-053 — doublon contre la base : rejeté.
    # ------------------------------------------------------------------
    def test_db_duplicate_rejected(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        first_rows = [
            header,
            ["CLI-A", "PA-001", "Produit A", 10, "PAL-A", 10, "LOT-A",
             date(2027, 1, 1)],
        ]
        first = self._import(_make_xlsx(first_rows), "a.xlsx")
        first.action_confirm()

        # Re-déposer le même fichier : la ligne est désormais un doublon DB.
        second = self._import(_make_xlsx(first_rows), "a.xlsx")
        self.assertEqual(second.duplicate_count, 1)

    def test_db_duplicate_without_pallet_reference(self):
        rows = [["client_ref", "product_ref", "quantity", "lot"],
                ["ARRIVAL-1", "PA-001", 10, "LOT-A"]]
        first = self._import(_make_csv(rows), "first.csv")
        first.action_confirm()
        repeated = self._import(_make_csv(rows), "repeated.csv")
        self.assertEqual(repeated.duplicate_count, 1)
        self.assertEqual(repeated.line_ids.rejection_detail["key"], "already_imported")

    def test_db_duplicate_with_and_without_pallet_reference_are_distinct(self):
        header = ["client_ref", "product_ref", "quantity", "lot", "pallet_ref"]
        no_ref = [header, ["ARRIVAL-2", "PA-001", 10, "LOT-A", ""]]
        with_ref = [header, ["ARRIVAL-2", "PA-001", 10, "LOT-A", "PAL-1"]]
        first = self._import(_make_csv(no_ref), "no_ref.csv")
        first.action_confirm()
        second = self._import(_make_csv(with_ref), "with_ref.csv")
        self.assertEqual(second.valid_count, 1)
        second.action_confirm()
        self.assertEqual(second.state, "confirmed")

        other_ref = [header, ["ARRIVAL-3", "PA-001", 10, "LOT-A", "PAL-1"]]
        third = self._import(_make_csv(other_ref), "other_ref.csv")
        third.action_confirm()
        fourth = self._import(_make_csv([
            header, ["ARRIVAL-3", "PA-001", 10, "LOT-A", ""]
        ]), "other_no_ref.csv")
        self.assertEqual(fourth.valid_count, 1)
        fourth.action_confirm()
        self.assertEqual(fourth.state, "confirmed")

    def test_db_duplicate_backstop_index_keeps_its_name_and_definition(self):
        """L'index unique déclaré par l'ORM garde le nom et la définition de
        celui que créait ``init`` : une base existante n'en a qu'un."""
        self.env.cr.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE tablename = 'wms_reception_listing_line' "
            "AND indexname LIKE %s",
            ["%duplicate_uniq"],
        )
        rows = self.env.cr.fetchall()
        self.assertEqual(len(rows), 1)
        name, definition = rows[0]
        self.assertEqual(name, "wms_reception_listing_line_imported_duplicate_uniq")
        self.assertIn("CREATE UNIQUE INDEX", definition)
        self.assertIn(
            "(company_id, owner_id, product_id, duplicate_lot_key, "
            "duplicate_client_ref_key, duplicate_pallet_ref_key)",
            definition,
        )
        self.assertIn("state", definition)
        self.assertIn("'imported'", definition)
        self.assertIn("duplicate_pallet_ref_key", definition)
        self.assertIn("<> ''", definition)

    def test_db_duplicate_is_case_and_whitespace_normalized(self):
        header = ["client_ref", "product_ref", "quantity", "lot"]
        first = self._import(
            _make_csv([header, [" Client-A ", "PA-001", 1, " Lot-A "]]),
            "first.csv",
        )
        first.action_confirm()

        duplicate = self._import(
            _make_csv([header, ["client-a", "PA-001", 1, "lot-a"]]),
            "duplicate.csv",
        )

        self.assertEqual(duplicate.duplicate_count, 1)
        self.assertEqual(first.line_ids.client_ref, "Client-A")
        self.assertEqual(first.line_ids.lot_name, "Lot-A")

    def test_in_file_duplicate_uses_unicode_casefold(self):
        header = ["client_ref", "product_ref", "quantity", "lot", "pallet_ref"]
        listing = self._import(
            _make_csv(
                [
                    header,
                    ["Straße", "PA-001", 1, "LOT-A", "Palette-A"],
                    ["STRASSE", "PA-001", 1, "lot-a", "palette-a"],
                ]
            ),
            "unicode_duplicate.csv",
        )

        self.assertEqual(listing.valid_count, 1)
        self.assertEqual(listing.duplicate_count, 1)

    def test_requalification_distinguishes_unreferenced_pallets(self):
        header = ["client_ref", "product_ref", "quantity", "lot", "pallet_ref"]
        listing = self._import(_make_csv([
            header,
            ["ARRIVAL-4", "PA-001", 10, "LOT-A", ""],
            ["ARRIVAL-4", "UNKNOWN", 10, "LOT-A", ""],
        ]), "requalify.csv")
        rejected = listing.line_ids.filtered(lambda line: line.state == "rejected")
        rejected.write({"product_ref": "PA-001", "pallet_ref": "   "})
        listing.action_requalify_rejected_lines()
        self.assertEqual(listing.valid_count, 2)
        self.assertFalse(rejected.pallet_ref)
        listing.action_confirm()
        self.assertEqual(len(listing.line_ids.pallet_id), 2)

    def test_requalification_rejects_same_referenced_pallet(self):
        header = ["client_ref", "product_ref", "quantity", "lot", "pallet_ref"]
        listing = self._import(_make_csv([
            header,
            ["ARRIVAL-5", "PA-001", 10, "LOT-A", "PAL-A"],
            ["ARRIVAL-5", "UNKNOWN", 10, "LOT-A", "PAL-A"],
        ]), "requalify.csv")
        rejected = listing.line_ids.filtered(lambda line: line.state == "rejected")
        rejected.write({"product_ref": "PA-001"})
        listing.action_requalify_rejected_lines()
        self.assertEqual(listing.valid_count, 1)
        self.assertEqual(rejected.rejection_detail["key"], "duplicate_in_listing")

    # ------------------------------------------------------------------
    # FLOW-035 — correction + réimport, pas de duplication.
    # ------------------------------------------------------------------
    def test_correction_and_reimport(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        bad = [
            header,
            ["CLI-1", "", "Produit A", 10, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
        ]
        listing = self._import(_make_xlsx(bad), "bad.xlsx")
        self.assertEqual(listing.rejected_count, 1)
        rejected = listing.line_ids.filtered(lambda row: row.state == "rejected")
        rejected.write({"product_ref": "PA-001"})
        listing.action_requalify_rejected_lines()
        self.assertEqual(rejected.state, "valid")
        listing.action_confirm()
        self.assertEqual(listing.imported_count, 1)
        self.assertEqual(len(listing.line_ids.mapped("pallet_id")), 1)

    def test_requalification_is_guarded_after_confirmation(self):
        listing = self.env["wms.reception.listing"].with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        ).create(
            {"owner_id": self.owner.id, "state": "confirmed"}
        )
        self.env["wms.reception.listing.line"].with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        ).create(
            {
                "listing_id": listing.id,
                "state": "rejected",
                "rejection_reason": "missing: product reference is required.",
            }
        )
        with self.assertRaises(UserError):
            listing.action_requalify_rejected_lines()

    def test_valid_line_is_immutable_until_explicit_requalification(self):
        rows = [
            ["client_ref", "product_ref", "quantity", "lot"],
            ["C-IMMUTABLE", "PA-001", 1, "LOT-IMMUTABLE"],
        ]
        listing = self._import(_make_csv(rows), "immutable.csv")
        line = listing.line_ids

        with self.assertRaises(AccessError):
            line.write({"quantity": 2})

        line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {
                "state": "rejected",
                "rejection_reason": "missing: correction required.",
            }
        )
        line.write({"quantity": 2})
        self.assertEqual(line.state, "rejected")
        listing.action_requalify_rejected_lines()
        self.assertEqual(line.state, "valid")
        self.assertEqual(line.quantity, 2)

    def test_confirmation_rechecks_valid_line_safety(self):
        listing = self.env["wms.reception.listing"].with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        ).create({"owner_id": self.owner.id, "state": "analyzed"})
        self.env["wms.reception.listing.line"].with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        ).create([
            {
                "listing_id": listing.id,
                "client_ref": "C-SAFE-1",
                "product_ref": "PA-001",
                "product_id": self.product_a.id,
                "quantity": 1,
                "cartons_per_pallet": 2,
                "pallet_ref": "PAL-SAFETY",
            },
            {
                "listing_id": listing.id,
                "client_ref": "C-SAFE-2",
                "product_ref": "PB-002",
                "product_id": self.product_b.id,
                "quantity": 1,
                "cartons_per_pallet": 2,
                "pallet_ref": "PAL-SAFETY",
            },
        ])

        self.assertFalse(listing.action_confirm())
        self.assertEqual(listing.state, "analyzed")
        self.assertEqual(listing.rejected_count, 2)

    def test_initial_duplicate_check_is_company_scoped_and_generic(self):
        rows = [
            ["client_ref", "product_ref", "quantity", "lot"],
            ["C-COMPANY", "PA-001", 1, "LOT-COMPANY"],
        ]
        first = self._import(_make_csv(rows), "first.csv")
        first.action_confirm()

        duplicate = self._import(_make_csv(rows), "duplicate.csv")
        self.assertNotIn(first.name, duplicate.line_ids.rejection_reason)

        company = self.env["res.company"].create({"name": "Other Company"})
        wizard = self.env["wms.reception.listing.import"].with_context(
            allowed_company_ids=[company.id]
        ).create(
            {
                "owner_id": self.owner.id,
                "file": _make_csv(rows),
                "filename": "other-company.csv",
                "company_id": company.id,
            }
        )
        wizard.action_import()
        self.assertEqual(wizard.listing_id.valid_count, 1)
        self.assertEqual(wizard.listing_id.duplicate_count, 0)

    def test_confirmation_conflict_quarantines_without_rollback(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-1", "PA-001", "Produit A", 10, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "listing.xlsx")
        # Both imports analyze before either materializes; confirming the
        # competing one models the race that the confirmation recheck covers.
        competing = self._import(_make_xlsx(rows), "competing.xlsx")
        competing.action_confirm()
        # Aucune palette créée : rien à imprimer non plus.
        self.assertFalse(listing.action_confirm())
        self.assertFalse(listing.line_ids.pallet_id)
        self.assertEqual(listing.state, "analyzed")
        self.assertEqual(listing.rejected_count, 1)
        self.assertTrue(listing.line_ids.rejection_reason.startswith("duplicate:"))

    def test_stock_user_cannot_forge_normalized_duplicate_keys(self):
        header = ["client_ref", "product_ref", "quantity", "pallet_ref", "lot"]
        rows = [header, ["CLI-GUARD", "PA-001", 2, "PAL-GUARD", "LOT-GUARD"]]
        first = self._import(_make_csv(rows), "first_guard.csv")
        second = self._import(_make_csv(rows), "second_guard.csv")
        line = second.line_ids
        stock_user = self.env["res.users"].create(
            {
                "name": "Stock duplicate key guard",
                "login": "listing_duplicate_key_stock_user",
                "group_ids": [(6, 0, self.env.ref("stock.group_stock_user").ids)],
            }
        )
        for field in (
            "duplicate_lot_key", "duplicate_client_ref_key",
            "duplicate_pallet_ref_key",
        ):
            original = line[field]
            with self.assertRaisesRegex(AccessError, "server-managed"):
                line.with_user(stock_user).write({field: ""})
            self.assertEqual(line[field], original)

        first.action_confirm()
        self.assertFalse(second.action_confirm())
        self.assertEqual(second.line_ids.rejection_detail["key"], "already_imported")
        self.assertFalse(second.line_ids.pallet_id)

    def test_import_report_opens_native_exportable_list(self):
        listing = self.env["wms.reception.listing"].create(
            {"owner_id": self.owner.id}
        )
        action = listing.action_open_import_report()
        self.assertEqual(action["res_model"], "wms.reception.listing.line")
        self.assertEqual(action["domain"], [("listing_id", "=", listing.id)])

    # ------------------------------------------------------------------
    # FLOW-036 — confirmation : picking brouillon + palettes.
    # ------------------------------------------------------------------
    def test_confirmation_creates_picking_and_pallets(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-1", "PA-001", "Produit A", 10, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
            ["CLI-2", "PA-001", "Produit A", 8, "PAL-2", 8, "LOT-2",
             date(2027, 2, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "listing.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 2)
        # Guide A.2 : les palettes créées sont au format Euro par défaut.
        self.assertEqual(
            pallets.dimension_id, self.env.ref("wms_pallet.pallet_dimension_euro")
        )
        self.assertEqual(listing.state, "confirmed")
        self.assertTrue(listing.picking_id)
        # Depuis R1 (2026-09-23), la réception annoncée porte ses lignes
        # attendues ; elle reste un brouillon tant que la valeur déclarée
        # n'est pas saisie (wms_reception_valuation).
        self.assertEqual(listing.picking_id.state, "draft")
        self.assertEqual(sum(listing.picking_id.move_ids.mapped("product_uom_qty")), 18)
        self.assertEqual(listing.picking_id.picking_type_id.code, "incoming")

    def test_confirmation_links_each_pallet_to_the_reception(self):
        """Dès la confirmation, chaque palette créée porte sa réception.

        Sans ce lien, la palette ignore d'où elle vient et la réception
        n'affiche aucune palette tant que le contrôle n'est pas validé.
        Le champ appartient à wms_reception_valuation, dont ce module ne
        dépend pas.
        """
        if "picking_id" not in self.env["wms.pallet"]._fields:
            self.skipTest("wms_reception_valuation n'est pas installé")
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-1", "PA-001", "Produit A", 10, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
            ["CLI-2", "PA-001", "Produit A", 8, "PAL-2", 8, "LOT-2",
             date(2027, 2, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "listing.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 2)
        self.assertEqual(pallets.mapped("picking_id"), listing.picking_id)

    def test_same_pallet_with_multiple_products_is_rejected(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-1", "PA-001", "Produit A", 5, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
            ["CLI-2", "PB-002", "Produit B", 5, "PAL-1", 10, "LOT-2",
             date(2027, 1, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "mixed_pallet.xlsx")
        self.assertEqual(listing.valid_count, 0)
        self.assertEqual(listing.rejected_count, 2)
        self.assertTrue(
            all(
                "multiple products" in reason
                for reason in listing.line_ids.mapped("rejection_reason")
            )
        )

    # ------------------------------------------------------------------
    # Le rapport d'import doit compter TOUS les motifs de rejet :
    # la somme des compteurs par motif doit toujours reconstituer
    # ``rejected_count``, y compris pour ``unknown_product`` (le cas le
    # plus fréquent en production) et ``inconsistent``.
    # ------------------------------------------------------------------
    def test_report_counters_cover_every_rejection_reason(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            # missing: référence client absente.
            ["", "PA-001", "Produit A", 5, "PAL-MISS", 5, "LOT-MISS",
             date(2027, 1, 1)],
            # valide, puis dupliquée (doublon interne au fichier).
            ["CLI-DUP", "PA-001", "Produit A", 5, "PAL-DUP1", 5, "LOT-DUP",
             date(2027, 1, 1)],
            ["CLI-DUP", "PA-001", "Produit A", 5, "PAL-DUP1", 5, "LOT-DUP",
             date(2027, 1, 1)],
            # unknown_product : article absent du catalogue.
            ["CLI-UNK", "PA-999-UNKNOWN", "Article inconnu", 5, "PAL-UNK", 5,
             "LOT-UNK", date(2027, 1, 1)],
            # inconsistent : même palette, deux articles différents.
            ["CLI-INC1", "PA-001", "Produit A", 5, "PAL-INC", 10, "LOT-INC1",
             date(2027, 1, 1)],
            ["CLI-INC2", "PB-002", "Produit B", 5, "PAL-INC", 10, "LOT-INC2",
             date(2027, 1, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "multi_motifs.xlsx")

        self.assertEqual(listing.valid_count, 1)
        self.assertEqual(listing.rejected_count, 5)
        self.assertEqual(listing.missing_data_count, 1)
        self.assertEqual(listing.duplicate_count, 1)
        self.assertEqual(listing.unknown_product_count, 1)
        self.assertEqual(listing.inconsistent_count, 2)
        # L'assertion qui compte vraiment : aucun motif de rejet ne se
        # perd, quel que soit son préfixe — la somme des compteurs par
        # motif reconstitue exactement le total des lignes rejetées.
        self.assertEqual(
            listing.missing_data_count
            + listing.duplicate_count
            + listing.unknown_product_count
            + listing.inconsistent_count,
            listing.rejected_count,
        )

    def test_controlled_multi_lot_merge_respects_inv_064(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-1", "PA-001", "Produit A", 5, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
            ["CLI-2", "PA-001", "Produit A", 5, "PAL-1", 10, "LOT-2",
             date(2027, 2, 1)],
        ]
        # Une palette multi-lots n'est acceptée que si la société le permet.
        self.env.company.wms_accept_multi_lot_pallet = True
        listing = self._import(_make_xlsx(rows), "multi_lot.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 1)
        self.assertEqual(pallets.carton_qty, 10)
        self.assertEqual(len(pallets.lot_line_ids), 2)
        self.assertEqual(sum(pallets.lot_line_ids.mapped("carton_qty")), 10)
        # Chaque ligne de lot garde son annonce, que le comptage ne réécrit pas.
        self.assertEqual(
            sorted(
                (lot.announced_lot_id.name, lot.announced_expiry_date, lot.announced_carton_qty)
                for lot in pallets.lot_line_ids
            ),
            [("LOT-1", date(2027, 1, 1), 5), ("LOT-2", date(2027, 2, 1), 5)],
        )
        for lot in pallets.lot_line_ids:
            self.assertEqual(lot.announced_lot_id, lot.lot_id)
        # Seul le serveur l'écrit : un magasinier ne la forge pas par RPC.
        stock_user = self.env["res.users"].create(
            {
                "name": "Magasinier annonce",
                "login": "listing_announcement_stock_user",
                "group_ids": [(6, 0, self.env.ref("stock.group_stock_user").ids)],
            }
        )
        allocation = pallets.lot_line_ids[0]
        with self.assertRaisesRegex(AccessError, "server-managed"):
            allocation.with_user(stock_user).write({"announced_carton_qty": 99})
        with self.assertRaisesRegex(AccessError, "server-managed"):
            self.env["wms.pallet.lot"].with_user(stock_user).create(
                {"pallet_id": pallets.id, "carton_qty": 1, "announced_carton_qty": 1}
            )
        with self.assertRaisesRegex(AccessError, "server-managed"):
            self.env["wms.pallet.lot"].with_user(stock_user).with_context(
                default_announced_carton_qty=1
            ).create({"pallet_id": pallets.id, "carton_qty": 1})
        self.assertEqual(allocation.announced_carton_qty, 5)

    def test_same_pallet_same_lot_with_different_client_refs_is_aggregated(self):
        rows = [
            [
                "client_ref", "product_ref", "quantity", "pallet_ref",
                "cartons/palette", "lot", "dlc",
            ],
            ["CLI-1", "PA-001", 5, "PAL-SAME-LOT", 10, "LOT-SAME", date(2027, 1, 1)],
            ["CLI-2", "PA-001", 5, "PAL-SAME-LOT", 10, "LOT-SAME", date(2027, 1, 1)],
        ]

        listing = self._import(_make_csv(rows), "same_lot.csv")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id

        self.assertEqual(len(pallets), 1)
        self.assertEqual(listing.imported_count, 2)
        self.assertEqual(len(pallets.lot_line_ids), 1)
        self.assertEqual(pallets.lot_line_ids.carton_qty, 10)

    # ------------------------------------------------------------------
    # Valeur déclarée d'une palette sur plusieurs lignes (décision du
    # 17 octobre 2026) : chaque ligne porte la valeur de son contenu, la
    # palette en reçoit la somme, comme ses cartons.
    # ------------------------------------------------------------------
    def test_multi_lot_pallet_declared_value_is_summed(self):
        rows = [
            [
                "client_ref", "product_ref", "quantity", "pallet_ref",
                "cartons/palette", "lot", "dlc", "declared_value",
            ],
            ["CLI-1", "PA-001", 5, "PAL-VAL", 10, "LOT-1", date(2027, 1, 1), 100],
            ["CLI-2", "PA-001", 5, "PAL-VAL", 10, "LOT-2", date(2027, 2, 1), 50],
            ["CLI-3", "PA-001", 10, "PAL-ONE", 10, "LOT-3", date(2027, 3, 1), 80],
        ]
        self.env.company.wms_accept_multi_lot_pallet = True
        listing = self._import(_make_xlsx(rows), "pallet_values.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        merged = pallets.filtered(lambda pallet: pallet.client_ref == "CLI-1")
        single = pallets.filtered(lambda pallet: pallet.client_ref == "CLI-3")

        self.assertEqual(len(pallets), 2)
        self.assertEqual(merged.carton_qty, 10)
        self.assertEqual(merged.declared_value, 150.0)
        self.assertEqual(single.declared_value, 80.0)

    def test_same_lot_pallet_declared_value_is_summed(self):
        rows = [
            [
                "client_ref", "product_ref", "quantity", "pallet_ref",
                "cartons/palette", "lot", "dlc", "declared_value",
            ],
            ["CLI-1", "PA-001", 5, "PAL-SAME-VAL", 10, "LOT-SAME", date(2027, 1, 1), 100],
            ["CLI-2", "PA-001", 5, "PAL-SAME-VAL", 10, "LOT-SAME", date(2027, 1, 1), 50],
        ]

        listing = self._import(_make_csv(rows), "same_lot_values.csv")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id

        self.assertEqual(len(pallets), 1)
        self.assertEqual(pallets.declared_value, 150.0)

    def test_pallet_declared_value_overflow_is_refused(self):
        rows = [
            [
                "client_ref", "product_ref", "quantity", "pallet_ref",
                "cartons/palette", "lot", "dlc", "declared_value",
            ],
            # Chaque valeur s'arrondit à la devise, pas leur somme (une valeur
            # qui ne s'arrondit pas seule est mise en quarantaine à l'import).
            ["CLI-1", "PA-001", 5, "PAL-HUGE", 10, "LOT-HUGE", date(2027, 1, 1), "9.5e305"],
            ["CLI-2", "PA-001", 5, "PAL-HUGE", 10, "LOT-HUGE", date(2027, 1, 1), "9.5e305"],
        ]

        listing = self._import(_make_csv(rows), "huge_values.csv")
        self.assertEqual(listing.valid_count, 2)

        with self.assertRaisesRegex(UserError, "PAL-HUGE"):
            listing.action_confirm()

    # ------------------------------------------------------------------
    # Poids d'une palette sur plusieurs lignes : chaque ligne porte le
    # poids de son contenu, la palette en reçoit la somme, comme ses
    # cartons, sa valeur déclarée et le poids attendu par la fiche de
    # contrôle.
    # ------------------------------------------------------------------
    def test_multi_lot_pallet_weight_is_summed(self):
        rows = [
            [
                "client_ref", "product_ref", "quantity", "pallet_ref",
                "cartons/palette", "lot", "dlc", "weight",
            ],
            ["CLI-1", "PA-001", 5, "PAL-KG", 10, "LOT-1", date(2027, 1, 1), 120.5],
            ["CLI-2", "PA-001", 5, "PAL-KG", 10, "LOT-2", date(2027, 2, 1), 80],
            ["CLI-3", "PA-001", 10, "PAL-ONE-KG", 10, "LOT-3", date(2027, 3, 1), 300],
        ]
        self.env.company.wms_accept_multi_lot_pallet = True
        listing = self._import(_make_xlsx(rows), "pallet_weights.xlsx")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        merged = pallets.filtered(lambda pallet: pallet.client_ref == "CLI-1")
        single = pallets.filtered(lambda pallet: pallet.client_ref == "CLI-3")

        self.assertEqual(len(pallets), 2)
        self.assertAlmostEqual(merged.weight, 200.5)
        self.assertEqual(single.weight, 300.0)

    def test_same_lot_pallet_weight_is_summed(self):
        rows = [
            [
                "client_ref", "product_ref", "quantity", "pallet_ref",
                "cartons/palette", "lot", "dlc", "weight",
            ],
            ["CLI-1", "PA-001", 5, "PAL-SAME-KG", 10, "LOT-SAME", date(2027, 1, 1), 100],
            ["CLI-2", "PA-001", 5, "PAL-SAME-KG", 10, "LOT-SAME", date(2027, 1, 1), 50],
        ]

        listing = self._import(_make_csv(rows), "same_lot_weights.csv")
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id

        self.assertEqual(len(pallets), 1)
        self.assertEqual(pallets.weight, 150.0)

    def test_pallet_weight_overflow_is_refused(self):
        rows = [
            [
                "client_ref", "product_ref", "quantity", "pallet_ref",
                "cartons/palette", "lot", "dlc", "weight",
            ],
            ["CLI-1", "PA-001", 5, "PAL-HEAVY", 10, "LOT-HEAVY", date(2027, 1, 1), "1.7e308"],
            ["CLI-2", "PA-001", 5, "PAL-HEAVY", 10, "LOT-HEAVY", date(2027, 1, 1), "1.7e308"],
        ]

        listing = self._import(_make_csv(rows), "heavy_weights.csv")
        self.assertEqual(listing.valid_count, 2)

        with self.assertRaisesRegex(UserError, "PAL-HEAVY"):
            listing.action_confirm()

    def test_non_finite_numeric_values_are_quarantined(self):
        rows = [
            ["client_ref", "product_ref", "quantity", "declared_value", "weight"],
            ["C-NAN", "PA-001", "NaN", 1, 1],
            ["C-INF", "PA-001", "Infinity", 1, 1],
            ["C-OVERFLOW", "PA-001", "1e309", 1, 1],
            ["C-VALUE", "PA-001", 1, "NaN", 1],
            ["C-WEIGHT", "PA-001", 1, 1, "-Infinity"],
        ]

        listing = self._import(_make_csv(rows), "non_finite.csv")

        self.assertEqual(listing.valid_count, 0)
        self.assertEqual(listing.rejected_count, 5)
        self.assertTrue(
            all(
                "numeric value is invalid" in reason
                for reason in listing.line_ids.mapped("rejection_reason")
            )
        )
        self.assertTrue(
            all(
                math.isfinite(line.declared_value) and math.isfinite(line.weight)
                for line in listing.line_ids
            )
        )

    def test_empty_optional_numeric_cells_take_defaults(self):
        """An empty or blank « Cartons par palette », « Valeur déclarée » or
        « Poids » cell reads as an absent column, in CSV as in XLSX: the line
        is valid with the field's default. The quantity stays mandatory."""
        rows = [
            [
                "Référence client", "Article", "Quantité", "Cartons par palette",
                "Valeur déclarée", "Poids",
            ],
            ["C-EMPTY", "PA-001", 5, "", "", ""],
            ["C-BLANK", "PA-001", 5, " ", " ", " "],
            ["C-NO-QTY", "PA-001", "", 10, 1, 1],
        ]
        for make, filename in ((_make_csv, "empty.csv"), (_make_xlsx, "empty.xlsx")):
            with self.subTest(filename=filename):
                listing = self._import(make(rows), filename)
                lines = {line.client_ref: line for line in listing.line_ids}
                for client_ref in ("C-EMPTY", "C-BLANK"):
                    line = lines[client_ref]
                    self.assertEqual(line.state, "valid", line.rejection_reason)
                    self.assertEqual(line.quantity, 5)
                    self.assertEqual(line.cartons_per_pallet, 0)
                    self.assertEqual(line.declared_value, 0.0)
                    self.assertEqual(line.weight, 0.0)
                no_quantity = lines["C-NO-QTY"]
                self.assertEqual(no_quantity.state, "rejected")
                self.assertIn("quantity must be positive", no_quantity.rejection_reason)

    def test_invalid_numeric_value_names_the_file_column(self):
        """A value that is not a number rejects the line with the column
        header the user reads in the file, never the technical field name."""
        rows = [
            ["Référence client", "Article", "Quantité", "Valeur déclarée", "Poids"],
            ["C-ABC", "PA-001", 5, "abc", "n/a"],
        ]
        for make, filename in ((_make_csv, "invalid.csv"), (_make_xlsx, "invalid.xlsx")):
            with self.subTest(filename=filename):
                listing = self._import(make(rows), filename)
                line = listing.line_ids
                self.assertEqual(line.state, "rejected")
                self.assertIn(
                    "numeric value is invalid for: Valeur déclarée, Poids.",
                    line.rejection_reason,
                )
                self.assertNotIn("declared_value", line.rejection_reason)
                self.assertNotIn("weight", line.rejection_reason)

    def test_negative_numeric_values_are_quarantined(self):
        """A negative declared value, weight or carton count is refused: the
        line is quarantined with the field named and keeps the file value, the
        quantity excepted (its column floor keeps it at zero). Zero stays an
        accepted value."""
        rows = [
            [
                "client_ref", "product_ref", "quantity", "cartons_per_pallet",
                "declared_value", "weight",
            ],
            ["C-VALUE", "PA-001", 1, 1, -100, 1],
            ["C-WEIGHT", "PA-001", 1, 1, 1, -5],
            ["C-CARTONS", "PA-001", 1, -1, 1, 1],
            ["C-QTY", "PA-001", -3, 1, 1, 1],
            ["C-FRACTION", "PA-001", 1, -0.5, 1, 1],
            ["C-ZERO", "PA-001", 1, 0, 0, 0],
        ]

        listing = self._import(_make_csv(rows), "negative.csv")

        lines = {line.client_ref: line for line in listing.line_ids}
        self.assertEqual(lines["C-ZERO"].state, "valid")
        for client_ref, field, kept in (
            ("C-VALUE", "declared_value", -100),
            ("C-WEIGHT", "weight", -5),
            ("C-CARTONS", "cartons_per_pallet", -1),
            ("C-QTY", "quantity", 0),
            ("C-FRACTION", "cartons_per_pallet", -1),
        ):
            line = lines[client_ref]
            self.assertEqual(line.state, "rejected", client_ref)
            self.assertIn("cannot be negative", line.rejection_reason)
            self.assertIn(field, line.rejection_reason)
            self.assertEqual(line[field], kept, client_ref)

    def test_negative_value_leaves_quarantine_only_corrected(self):
        """Requalifying a quarantined negative without correcting it keeps the
        line rejected, typing another negative is refused, zero lets it pass."""
        rows = [
            [
                "client_ref", "product_ref", "quantity", "cartons_per_pallet",
                "declared_value", "weight",
            ],
            ["C-VALUE", "PA-001", 1, 1, -100, 1],
            ["C-WEIGHT", "PA-001", 1, 1, 1, -5],
            ["C-CARTONS", "PA-001", 1, -1, 1, 1],
        ]
        listing = self._import(_make_csv(rows), "requalify.csv")
        lines = {line.client_ref: line for line in listing.line_ids}

        listing.action_requalify_rejected_lines()

        for client_ref, field in (
            ("C-VALUE", "declared_value"),
            ("C-WEIGHT", "weight"),
            ("C-CARTONS", "cartons_per_pallet"),
        ):
            line = lines[client_ref]
            self.assertEqual(line.state, "rejected", client_ref)
            self.assertIn(field, line.rejection_reason)
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                line.write({field: -2})
            line.write({field: 0})
        listing.action_requalify_rejected_lines()
        self.assertEqual(set(listing.line_ids.mapped("state")), {"valid"})

    def test_negative_value_is_refused_outside_quarantine(self):
        """No line but a rejected one stores a negative: neither a direct
        server-side creation nor a move out of quarantine."""
        rows = [
            ["client_ref", "product_ref", "quantity", "declared_value"],
            ["C-1", "PA-001", 1, -10],
        ]
        listing = self._import(_make_csv(rows), "outside.csv")
        line = listing.line_ids.with_context(
            **{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        )
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            line.write({"state": "valid", "rejection_reason": False})
        for field in ("declared_value", "weight", "cartons_per_pallet"):
            with (
                self.subTest(field=field),
                self.assertRaises(ValidationError),
                self.env.cr.savepoint(),
            ):
                line.create(
                    {
                        "listing_id": listing.id,
                        "client_ref": "C-2",
                        "product_ref": "PA-001",
                        "product_id": self.product_a.id,
                        "quantity": 1,
                        field: -1,
                        "state": "valid",
                    }
                )

    def test_multi_lot_pallet_keeps_unknown_lot_and_dlc_line(self):
        """INV-052 unknown data remains represented in a multi-lot pallet."""
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["CLI-1", "PA-001", "Produit A", 5, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
            ["CLI-2", "PA-001", "Produit A", 5, "PAL-1", 10, "", ""],
        ]
        self.env.company.wms_accept_multi_lot_pallet = True
        listing = self._import(_make_xlsx(rows), "known_and_unknown_lot.xlsx")

        listing.action_confirm()
        pallets = listing.line_ids.pallet_id

        self.assertEqual(listing.state, "confirmed")
        self.assertEqual(len(pallets), 1)
        self.assertEqual(pallets.carton_qty, 10)
        self.assertEqual(len(pallets.lot_line_ids), 2)
        self.assertEqual(sum(pallets.lot_line_ids.mapped("carton_qty")), 10)
        unknown_line = pallets.lot_line_ids.filtered(
            lambda lot_line: not lot_line.lot_id and not lot_line.expiry_date
        )
        self.assertEqual(len(unknown_line), 1)
        self.assertEqual(unknown_line.carton_qty, 5)

    # ------------------------------------------------------------------
    # Palette multi-lots : un réglage de la société (décision du 11
    # octobre 2026). Désactivé par défaut, ses lignes sont rejetées.
    # ------------------------------------------------------------------
    MULTI_LOT_HEADER = [
        "client_ref", "product_ref", "quantity", "pallet_ref",
        "cartons/palette", "lot", "dlc",
    ]

    def _multi_lot_rows(self):
        return [
            self.MULTI_LOT_HEADER,
            ["ML-1", "PA-001", 5, "PAL-ML", 10, "LOT-1", date(2027, 1, 1)],
            ["ML-2", "PA-001", 5, "PAL-ML", 10, "LOT-2", date(2027, 2, 1)],
            # Un lot connu et un lot inconnu : la palette peut porter deux lots.
            ["MU-1", "PA-001", 4, "PAL-MU", 8, "LOT-3", date(2027, 1, 1)],
            ["MU-2", "PA-001", 4, "PAL-MU", 8, "", ""],
            ["SL-1", "PA-001", 6, "PAL-SL", 6, "LOT-4", date(2027, 1, 1)],
        ]

    def test_multi_lot_pallet_rejected_when_the_setting_is_off(self):
        self.assertFalse(self.env.company.wms_accept_multi_lot_pallet)
        listing = self._import(_make_csv(self._multi_lot_rows()), "multi_lot.csv")

        rejected = listing.line_ids.filtered(lambda row: row.state == "rejected")
        self.assertEqual(
            sorted(rejected.mapped("client_ref")), ["ML-1", "ML-2", "MU-1", "MU-2"]
        )
        for line in rejected:
            self.assertTrue(line.rejection_reason.startswith("inconsistent: "))
            self.assertIn(line.pallet_ref, line.rejection_reason)
        self.assertEqual(listing.inconsistent_count, 4)
        self.assertEqual(listing.rejected_count, 4)

        listing.action_confirm()
        self.assertEqual(listing.imported_count, 1)
        self.assertEqual(listing.line_ids.pallet_id.client_ref, "SL-1")
        self.assertFalse(rejected.pallet_id)

    def test_multi_lot_pallet_keeps_its_existing_carton_reasons(self):
        """Un groupe déjà incohérent garde son motif d'avant le réglage."""
        self.assertFalse(self.env.company.wms_accept_multi_lot_pallet)
        rows = [
            self.MULTI_LOT_HEADER,
            # Totaux déclarés contradictoires.
            ["CT-1", "PA-001", 5, "PAL-CT", 10, "LOT-1", date(2027, 1, 1)],
            ["CT-2", "PA-001", 5, "PAL-CT", 12, "LOT-2", date(2027, 2, 1)],
            # Somme différente du total déclaré (INV-064).
            ["SU-1", "PA-001", 5, "PAL-SU", 20, "LOT-3", date(2027, 1, 1)],
            ["SU-2", "PA-001", 5, "PAL-SU", 20, "LOT-4", date(2027, 2, 1)],
        ]
        listing = self._import(_make_csv(rows), "multi_lot_cartons.csv")

        reasons = {line.client_ref: line.rejection_reason for line in listing.line_ids}
        conflicting = (
            "inconsistent: pallet 'PAL-CT' has conflicting declared carton totals."
        )
        summed = (
            "inconsistent: lines for pallet 'PAL-SU' sum 10 cartons but declared "
            "total is 20 (INV-064)."
        )
        self.assertEqual(
            reasons,
            {"CT-1": conflicting, "CT-2": conflicting, "SU-1": summed, "SU-2": summed},
        )

    def test_multi_lot_pallet_grouped_when_the_setting_is_on(self):
        self.env.company.wms_accept_multi_lot_pallet = True
        listing = self._import(_make_csv(self._multi_lot_rows()), "multi_lot.csv")

        self.assertEqual(listing.rejected_count, 0)
        listing.action_confirm()
        self.assertEqual(listing.imported_count, 5)
        self.assertEqual(len(listing.line_ids.pallet_id), 3)
        by_ref = {line.pallet_ref: line.pallet_id for line in listing.line_ids}
        self.assertEqual(
            sorted(by_ref["PAL-ML"].lot_line_ids.lot_id.mapped("name")),
            ["LOT-1", "LOT-2"],
        )
        self.assertEqual(len(by_ref["PAL-MU"].lot_line_ids), 2)
        self.assertEqual(len(by_ref["PAL-SL"].lot_line_ids), 1)

    def test_multi_lot_setting_is_read_on_the_listing_company(self):
        """Le réglage de la société du listing décide, jamais celui de l'utilisateur."""
        other_company = self.env["res.company"].create({"name": "Multi-lot Company"})
        self.env.user.company_ids |= other_company
        self.env["stock.warehouse"].with_company(other_company).create(
            {"name": "Multi-lot Warehouse", "code": "MLW", "company_id": other_company.id}
        )
        self.assertNotEqual(self.env.company, other_company)
        rows = [
            self.MULTI_LOT_HEADER,
            ["CO-1", "PA-001", 5, "PAL-CO", 10, "LOT-1", date(2027, 1, 1)],
            ["CO-2", "PA-001", 5, "PAL-CO", 10, "LOT-2", date(2027, 2, 1)],
        ]

        # La société active refuse, celle du listing accepte : le listing accepte.
        other_company.wms_accept_multi_lot_pallet = True
        accepting = self._import(_make_csv(rows), "on.csv", company=other_company)
        self.assertEqual(accepting.rejected_count, 0)
        accepting.action_confirm()
        self.assertEqual(len(accepting.line_ids.pallet_id.lot_line_ids), 2)

        # La société active accepte, celle du listing refuse : le listing refuse.
        self.env.company.wms_accept_multi_lot_pallet = True
        other_company.wms_accept_multi_lot_pallet = False
        refusing = self._import(
            _make_csv(rows),
            "off.csv",
            owner=self.env["res.partner"].create({"name": "Client sans multi-lots"}),
            company=other_company,
        )
        self.assertEqual(refusing.inconsistent_count, 2)
        self.assertEqual(refusing.valid_count, 0)

    def test_multi_lot_setting_is_shown_in_the_inventory_settings(self):
        settings = self.env["res.config.settings"].create({})
        self.assertFalse(settings.wms_accept_multi_lot_pallet)
        settings.wms_accept_multi_lot_pallet = True
        settings.execute()
        self.assertTrue(self.env.company.wms_accept_multi_lot_pallet)
        arch = self.env["res.config.settings"].get_view(
            self.env.ref("stock.res_config_settings_view_form").id
        )["arch"]
        self.assertIn('name="wms_accept_multi_lot_pallet"', arch)

    def test_confirmation_uses_listing_company_when_not_active(self):
        other_company = self.env["res.company"].create({"name": "Other Company"})
        self.env.user.company_ids |= other_company
        self.env["stock.warehouse"].with_company(other_company).create(
            {
                "name": "Other Warehouse",
                "code": "OTH",
                "company_id": other_company.id,
            }
        )
        rows = [
            ["client_ref", "product_ref", "quantity", "lot"],
            ["C-OTHER", "PA-001", 1, "LOT-OTHER"],
        ]

        listing = self._import(
            _make_csv(rows), "other_company.csv", company=other_company
        )
        self.assertNotEqual(self.env.company, other_company)
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id

        self.assertEqual(listing.picking_id.company_id, other_company)
        self.assertEqual(listing.picking_id.picking_type_id.company_id, other_company)
        self.assertEqual(listing.picking_id.picking_type_id.warehouse_id.company_id, other_company)
        self.assertEqual(pallets.company_id, other_company)

    def test_disordered_columns(self):
        # Le fichier met les colonnes dans un ordre inattendu.
        header = [
            "pallet_ref", "lot", "dlc", "designation", "quantity",
            "client_ref", "product_ref", "cartons/palette",
        ]
        rows = [
            header,
            ["PAL-1", "LOT-1", date(2027, 1, 1), "Produit A", 5, "C-1", "PA-001", 5],
        ]
        listing = self._import(_make_xlsx(rows), "disorder.xlsx")
        self.assertEqual(listing.valid_count, 1)
        line = listing.line_ids.filtered(lambda row: row.state == "valid")
        self.assertEqual(line.client_ref, "C-1")
        self.assertEqual(line.product_id, self.product_a)

    # ------------------------------------------------------------------
    # Edge — toutes rejetées / toutes valides.
    # ------------------------------------------------------------------
    def test_all_rejected(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["", "PA-001", "Produit A", 10, "PAL-1", 10, "LOT-1", ""],
            ["C-1", "", "Produit A", 10, "PAL-2", 10, "LOT-2", ""],
            ["C-2", "PA-001", "Produit A", 0, "PAL-3", 10, "LOT-3", ""],
        ]
        listing = self._import(_make_xlsx(rows), "all_bad.xlsx")
        self.assertEqual(listing.rejected_count, 3)
        self.assertEqual(listing.valid_count, 0)

    def test_all_valid(self):
        header = [
            "client_ref", "product_ref", "designation", "quantity",
            "pallet_ref", "cartons/palette", "lot", "dlc",
        ]
        rows = [
            header,
            ["C-1", "PA-001", "Produit A", 10, "PAL-1", 10, "LOT-1",
             date(2027, 1, 1)],
            ["C-2", "PA-001", "Produit A", 8, "PAL-2", 8, "LOT-2",
             date(2027, 2, 1)],
        ]
        listing = self._import(_make_xlsx(rows), "all_good.xlsx")
        self.assertEqual(listing.valid_count, 2)
        self.assertEqual(listing.rejected_count, 0)

    def test_only_raw_file_attachment_is_copied_to_the_reception(self):
        rows = [
            ["client_ref", "product_ref", "quantity", "lot"],
            ["C-ATT", "PA-001", 1, "LOT-ATT"],
        ]
        listing = self._import(_make_csv(rows), "attachment.csv")
        note = self.env["ir.attachment"].create(
            {
                "name": "unrelated.txt",
                "raw": b"unrelated",
                "res_model": "wms.reception.listing",
                "res_id": listing.id,
                "mimetype": "text/plain",
            }
        )
        listing.action_confirm()
        note.invalidate_recordset()
        self.assertEqual(note.res_model, "wms.reception.listing")
        self.assertEqual(note.res_id, listing.id)
        on_picking = self.env["ir.attachment"].search([
            ("res_model", "=", "stock.picking"),
            ("res_id", "=", listing.picking_id.id),
        ])
        self.assertEqual(on_picking.mapped("name"), ["attachment.csv"])
        self.assertFalse(
            self.env["ir.attachment"].search_count([
                ("res_model", "=", "stock.picking"),
                ("res_field", "=", "raw_file"),
            ]),
            "aucune pièce jointe de champ n'est rattachée à une réception",
        )

    def test_upgrade_gives_a_moved_file_back_to_its_listing(self):
        """Migration 20.0.2.3.0 : un fichier déplacé par une ancienne
        confirmation revient à son listing, la réception en garde une copie."""
        rows = [
            ["client_ref", "product_ref", "quantity", "lot"],
            ["C-MOV", "PA-001", 1, "LOT-MOV"],
        ]
        listing = self._import(_make_csv(rows), "moved.csv")
        content = listing.raw_file.content
        listing.action_confirm()
        picking = listing.picking_id
        attachment_model = self.env["ir.attachment"]
        # L'état laissé par une confirmation d'avant 20.0.2.3.0.
        attachment_model.search(
            [("res_model", "=", "stock.picking"), ("res_id", "=", picking.id)]
        ).unlink()
        attachment_model.search([
            ("res_model", "=", "wms.reception.listing"),
            ("res_id", "=", listing.id),
            ("res_field", "=", "raw_file"),
        ]).write({"res_model": "stock.picking", "res_id": picking.id})
        listing.invalidate_recordset(["raw_file"])
        self.assertFalse(listing.raw_file)

        restore = self.env["wms.reception.listing"]._wms_restore_moved_raw_files
        self.assertEqual(restore(), listing)
        listing.invalidate_recordset(["raw_file"])
        self.assertEqual(listing.raw_file.content, content)
        on_picking = attachment_model.search(
            [("res_model", "=", "stock.picking"), ("res_id", "=", picking.id)]
        )
        self.assertEqual(on_picking.mapped("name"), ["moved.csv"])
        self.assertEqual(on_picking.raw.content, content)
        # Rejouable : rien ne bouge à la seconde passe.
        self.assertFalse(restore())
        self.assertEqual(
            attachment_model.search_count(
                [("res_model", "=", "stock.picking"), ("res_id", "=", picking.id)]
            ),
            1,
        )

    # ------------------------------------------------------------------
    # Un menu qui porte une action et un enfant n'est plus cliquable
    # ------------------------------------------------------------------

    def test_aucun_menu_du_module_ne_masque_sa_propre_action(self):
        """Odoo rend un menu à enfants comme un titre de section inerte.

        Le menu « Listings de réception » portait l'action de la liste *et*
        le menu d'import en enfant : le titre s'affichait, l'action n'était
        plus atteignable, et la liste des listings n'existait plus que par
        son URL. Le défaut est invisible en lecture du XML — il ne naît que
        de la combinaison — d'où un test qui interroge la règle plutôt que
        l'entrée fautive : tout menu de ce module qui gagnerait un enfant
        demain échouerait ici au lieu de disparaître en silence.
        """
        menus = self.env["ir.ui.menu"].with_context(active_test=False).search([])
        fautifs = []
        for menu in menus:
            donnee = self.env["ir.model.data"].search([
                ("model", "=", "ir.ui.menu"),
                ("res_id", "=", menu.id),
                ("module", "=", "wms_reception_listing"),
            ], limit=1)
            if not donnee:
                continue
            if menu.action and menu.child_id:
                fautifs.append(menu.complete_name)
        self.assertEqual(
            fautifs,
            [],
            "ces menus portent une action que leurs enfants rendent "
            "inatteignable : %s" % fautifs,
        )
