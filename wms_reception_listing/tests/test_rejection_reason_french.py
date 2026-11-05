# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le motif d'une ligne rejetée se lit en français, sans code brut.

Recette MKZ (guide, parties A) : l'onglet « Lignes à corriger » montrait
« missing:référence client obligatoire. ». Le code reste dans le motif
enregistré, que les compteurs du listing lisent ; seul l'affichage change.
"""
import importlib.util
from datetime import date
from pathlib import Path

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.orm.models import MAGIC_COLUMNS
from odoo.tests import Form

from ..models.security import SERVER_GUARD, SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase, make_csv

HEADER = [
    "client_ref", "product_ref", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc",
]
DLC = date(2027, 1, 31)
CODES = ("missing:", "duplicate:", "unknown_product:", "inconsistent:")
_POST_MIGRATE = (
    Path(__file__).parents[1] / "migrations" / "20.0.2.2.0" / "post-migrate.py"
)


def _post_migrate(cr):
    spec = importlib.util.spec_from_file_location(
        "wms_reception_listing_post_migrate_2_2", _POST_MIGRATE
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.migrate(cr, "20.0.2.1.0")


class TestRejectionReasonFrench(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("fr_FR")
        cls.env["ir.module.module"]._load_module_terms(
            ["wms_reception_listing"], ["fr_FR"]
        )

    def _french_listing(self, lang="fr_FR"):
        self.env = self.env(context=dict(self.env.context, lang=lang))
        rows = [
            HEADER,
            ["", "PA-001", 10, "PAL-1", 10, "LOT-1", DLC],
            ["CLI-2", "ZZ-404", 10, "PAL-2", 10, "LOT-2", DLC],
            ["CLI-3", "PA-001", 10, "PAL-3", 10, "LOT-3", DLC],
            ["CLI-3", "PA-001", 10, "PAL-3", 10, "LOT-3", DLC],
            ["CT-1", "PA-001", 5, "PAL-CT", 10, "LOT-4", DLC],
            ["CT-2", "PA-001", 5, "PAL-CT", 12, "LOT-5", DLC],
        ]
        return self._import(make_csv(rows), "motifs.csv")

    def test_shown_reason_names_its_category_in_french(self):
        listing = self._french_listing()
        shown = {
            line.sequence: line.rejection_message
            for line in listing.line_ids.filtered(lambda row: row.state == "rejected")
        }
        self.assertTrue(shown, "the fixture must reject lines")
        for message in shown.values():
            self.assertFalse(
                any(code in message for code in CODES),
                "raw code shown: %s" % message,
            )
        by_ref = {
            line.client_ref or "": line.rejection_message
            for line in listing.line_ids.filtered(lambda row: row.state == "rejected")
        }
        self.assertEqual(
            by_ref[""], "Donnée manquante : référence client obligatoire."
        )
        self.assertTrue(by_ref["CLI-2"].startswith("Article inconnu : "))
        self.assertEqual(
            by_ref["CLI-3"],
            "Doublon : doublon d'une ligne précédente de la même liste.",
        )
        self.assertEqual(
            by_ref["CT-1"],
            "Incohérence : la palette 'PAL-CT' présente des totaux de cartons "
            "déclarés contradictoires.",
        )

    def test_counters_still_read_the_stored_code(self):
        listing = self._french_listing()
        rejected = listing.line_ids.filtered(lambda row: row.state == "rejected")
        self.assertTrue(
            all(r.startswith(CODES) for r in rejected.mapped("rejection_reason"))
        )
        self.assertEqual(
            (
                listing.missing_data_count, listing.unknown_product_count,
                listing.duplicate_count, listing.inconsistent_count,
            ),
            (1, 1, 1, 2),
        )

    def test_a_reason_without_code_is_shown_as_is(self):
        listing = self._french_listing()
        line = listing.line_ids.filtered(lambda row: row.state == "rejected")[:1]
        line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {"rejection_reason": "Motif saisi sans catégorie.", "rejection_detail": False}
        )
        self.assertEqual(line.rejection_message, "Motif saisi sans catégorie.")

    def test_an_english_import_is_read_in_french(self):
        """Le détail suit la langue du lecteur, pas celle de l'import."""
        listing = self._french_listing(lang="en_US")
        rejected = listing.line_ids.filtered(lambda row: row.state == "rejected")
        self.assertIn(
            "client reference is required.",
            rejected.filtered(lambda row: not row.client_ref).rejection_reason,
        )
        by_ref = {
            line.client_ref or "": line.rejection_message
            for line in rejected.with_context(lang="fr_FR")
        }
        self.assertEqual(
            by_ref, {
                "": "Donnée manquante : référence client obligatoire.",
                "CLI-2": "Article inconnu : article 'ZZ-404' absent du catalogue "
                         "(la catégorie ONSSA est obligatoire et ne peut pas être "
                         "déduite).",
                "CLI-3": "Doublon : doublon d'une ligne précédente de la même liste.",
                "CT-1": "Incohérence : la palette 'PAL-CT' présente des totaux de "
                        "cartons déclarés contradictoires.",
                "CT-2": "Incohérence : la palette 'PAL-CT' présente des totaux de "
                        "cartons déclarés contradictoires.",
            },
        )

    def test_a_requalified_line_is_read_in_the_reader_language(self):
        listing = self._french_listing(lang="en_US")
        listing.action_requalify_rejected_lines()
        line = listing.line_ids.filtered(lambda row: not row.client_ref)
        self.assertEqual(line.state, "rejected")
        self.assertEqual(
            line.with_context(lang="fr_FR").rejection_message,
            "Donnée manquante : référence client obligatoire.",
        )

    def test_a_line_stored_before_the_detail_keeps_its_text(self):
        """Limite assumée, sans migration : le texte enregistré reste affiché."""
        listing = self._french_listing(lang="en_US")
        line = listing.line_ids.filtered(lambda row: not row.client_ref)
        line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {"rejection_reason": "missing: client reference is required.",
             "rejection_detail": False}
        )
        self.assertEqual(
            line.with_context(lang="fr_FR").rejection_message,
            "Donnée manquante : client reference is required.",
        )

    def test_listing_views_show_the_french_reason(self):
        arch = self.env["wms.reception.listing"].get_view(
            self.env.ref("wms_reception_listing.wms_reception_listing_view_form").id
        )["arch"]
        self.assertNotIn('name="rejection_reason"', arch)
        self.assertEqual(arch.count('name="rejection_message"'), 4)

    def test_lines_opened_alone_show_the_french_reason(self):
        """« Lignes à corriger » et le rapport d'import ouvrent les lignes seules."""
        listing = self._french_listing()
        Line = self.env["wms.reception.listing.line"]
        for action in (
            listing.action_open_rejected_lines(),
            listing.action_open_import_report(),
        ):
            for view_type in action["view_mode"].split(","):
                arch = Line.get_view(view_type=view_type)["arch"]
                self.assertNotIn('name="rejection_reason"', arch, view_type)
                self.assertIn('name="rejection_message"', arch, view_type)

    def _line_form(self, line):
        return Form(
            line, view="wms_reception_listing.wms_reception_listing_line_view_form"
        )

    def test_rejected_line_is_corrected_while_its_listing_is_analyzed(self):
        listing = self._french_listing()
        line = listing.line_ids.filtered(lambda row: row.client_ref == "CLI-2")
        with self._line_form(line) as form:
            form.product_ref = "PA-001"
        self.assertEqual(line.product_ref, "PA-001")

    def test_confirmed_listing_lines_cannot_be_changed_from_their_form(self):
        """Le rapport d'import d'un listing confirmé ne change plus (fiche A.2)."""
        listing = self._french_listing()
        listing.action_confirm()
        self.assertNotEqual(listing.state, "analyzed")
        line = listing.line_ids.filtered(lambda row: row.client_ref == "CLI-2")
        self.assertEqual(line.state, "rejected")
        form = self._line_form(line)
        for name in ("client_ref", "product_ref", "quantity", "pallet_ref",
                     "cartons_per_pallet", "lot_name", "expiry_date"):
            with self.assertRaises(AssertionError, msg=name):
                setattr(form, name, False)

    def test_a_confirmed_listing_line_is_refused_on_the_server(self):
        """La règle de la fiche vaut pour toute écriture, pas seulement le formulaire."""
        listing = self._french_listing()
        listing.action_confirm()
        line = listing.line_ids.filtered(lambda row: row.client_ref == "CLI-2")
        self.assertEqual(line.state, "rejected")
        refused = False
        # Lu après un try/except nu : un assertRaises rejouerait son point de
        # sauvegarde et cacherait une écriture partielle.
        try:
            line.write({"client_ref": "CHANGED", "product_ref": "PA-001"})
        except AccessError:
            refused = True
        line.invalidate_recordset()
        self.assertTrue(refused)
        self.assertEqual((line.client_ref, line.product_ref), ("CLI-2", "ZZ-404"))

    def _other_value(self, line, name):
        """Une valeur valide différente de celle de ``line`` pour ``name``."""
        field = line._fields[name]
        current = line[name]
        if field.type == "many2one":
            other = self.env[field.comodel_name].search(
                [("id", "!=", current.id)], limit=1
            )
            self.assertTrue(other, "no other %s to write" % field.comodel_name)
            return other.id
        if field.type == "selection":
            values = [key for key, _label in field._description_selection(self.env)]
            return next(key for key in values if key != current)
        if field.type == "boolean":
            return not current
        if field.type in ("integer", "float"):
            return (current or 0) + 1
        if field.type == "date":
            return date(2028, 6, 30)
        if field.type == "json":
            return {"key": "unknown_product", "args": ["X"]}
        self.assertIn(field.type, ("char", "text"), name)
        return "CHANGED"

    def test_a_closed_rejected_line_refuses_every_stored_field(self):
        """Une liste blanche, pas une liste noire : un champ futur est couvert."""
        listing = self._french_listing()
        listing.action_confirm()
        # De quoi écrire une autre valeur dans chaque champ relationnel.
        self._french_listing()
        self.env["res.company"].create({"name": "Autre société"})
        self.env["res.partner"].create({"name": "Autre client"})
        operator = self.env["res.users"].create({
            "name": "Magasinier motifs",
            "login": "rejection_operator",
            "group_ids": [(6, 0, [self.env.ref("stock.group_stock_user").id])],
        })
        line = listing.line_ids.filtered(lambda row: row.client_ref == "CLI-2")
        as_operator = line.with_user(operator)
        names = [
            name for name, field in line._fields.items()
            if field.store and name not in MAGIC_COLUMNS
        ]
        self.assertIn("owner_id", names)
        passed = []
        for name in names:
            before = line[name]
            value = self._other_value(line, name)
            with self.assertRaises((AccessError, UserError, ValidationError)):
                as_operator.write({name: value})
                self.env.flush_all()
            line.invalidate_recordset()
            if line[name] != before:
                passed.append(name)
        self.assertEqual(passed, [])
        # Seul le détail du motif, réservé au serveur, s'écrit encore : la mise
        # à jour 20.0.2.2.0 le rebâtit sur les lignes des listings confirmés.
        guarded = line.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD})
        guarded.write({"rejection_detail": {"key": "unknown_product", "args": ["X"]}})
        self.assertEqual(line.rejection_detail["args"], ["X"])
        refused = False
        try:
            guarded.write({"owner_id": self._other_value(line, "owner_id")})
        except AccessError:
            refused = True
        line.invalidate_recordset()
        self.assertTrue(refused)
        self.assertEqual(line.owner_id, listing.owner_id)

    def test_a_correction_waits_for_its_listing_lock(self):
        """Une confirmation en cours tient le listing : la correction n'écrit rien."""
        from unittest.mock import patch

        from odoo.exceptions import LockError

        listing = self._french_listing()
        line = listing.line_ids.filtered(lambda row: row.client_ref == "CLI-2")
        Listing = type(self.env["wms.reception.listing"])
        refused = False
        with patch.object(
            Listing, "lock_for_update", side_effect=LockError("Cannot grab a lock on records")
        ):
            try:
                line.write({"product_ref": "PA-001"})
            except LockError:
                refused = True
        line.invalidate_recordset()
        self.assertTrue(refused)
        self.assertEqual(line.product_ref, "ZZ-404")

    def _move_is_refused(self, line, listing):
        refused = False
        try:
            line.write({"listing_id": listing.id})
        except AccessError:
            refused = True
        line.invalidate_recordset()
        return refused

    def test_a_rejected_line_moves_only_between_analyzed_listings(self):
        """Déplacée, la ligne échapperait à la règle ou changerait un rapport clos."""
        confirmed = self._french_listing()
        confirmed.action_confirm()
        line = confirmed.line_ids.filtered(lambda row: row.client_ref == "CLI-2")
        analyzed = self._french_listing()
        self.assertEqual(analyzed.state, "analyzed")
        self.assertTrue(self._move_is_refused(line, analyzed))
        self.assertEqual(line.listing_id, confirmed)
        other_line = analyzed.line_ids.filtered(lambda row: row.client_ref == "CLI-2")
        self.assertEqual(other_line.state, "rejected")
        self.assertTrue(self._move_is_refused(other_line, confirmed))
        self.assertEqual(other_line.listing_id, analyzed)

    def test_an_old_english_line_reads_in_french_after_the_upgrade(self):
        listing = self._french_listing(lang="en_US")
        rejected = listing.line_ids.filtered(lambda row: row.state == "rejected")
        guard = {SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}
        rejected.with_context(**guard).write({"rejection_detail": False})
        # Le texte tel que l'import l'enregistrait avant : code sans espace.
        rejected.filtered(lambda row: not row.client_ref).with_context(**guard).write(
            {"rejection_reason": "missing:client reference is required."}
        )
        rejected.filtered(lambda row: row.client_ref == "CLI-3").with_context(
            **guard
        ).write({"rejection_reason": "duplicate: typed by hand."})
        self.env.flush_all()
        _post_migrate(self.env.cr)
        rejected.invalidate_recordset()
        by_ref = {
            line.client_ref or "": line.rejection_message
            for line in rejected.with_context(lang="fr_FR")
        }
        self.assertEqual(by_ref[""], "Donnée manquante : référence client obligatoire.")
        self.assertEqual(
            by_ref["CLI-2"],
            "Article inconnu : article 'ZZ-404' absent du catalogue (la "
            "catégorie ONSSA est obligatoire et ne peut pas être déduite).",
        )
        self.assertEqual(
            by_ref["CT-1"],
            "Incohérence : la palette 'PAL-CT' présente des totaux de cartons "
            "déclarés contradictoires.",
        )
        # Aucun modèle ne correspond : la ligne garde son texte.
        self.assertEqual(by_ref["CLI-3"], "Doublon : typed by hand.")
        self.assertFalse(
            rejected.filtered(lambda row: row.client_ref == "CLI-3").rejection_detail
        )

    def test_unrecognised_file_format_is_refused_in_french(self):
        """Guide A.1 : un fichier ni .xlsx ni .csv est refusé, en français."""
        self.env = self.env(context=dict(self.env.context, lang="fr_FR"))
        Listing = self.env["wms.reception.listing"]
        before = Listing.search_count([("owner_id", "=", self.owner.id)])
        with self.assertRaisesRegex(
            UserError,
            r"Type de fichier non pris en charge : 'pdf'\. Attendu : \.xlsx ou \.csv\.",
        ):
            self._import(make_csv([HEADER]), "listing.pdf")
        self.assertEqual(
            Listing.search_count([("owner_id", "=", self.owner.id)]), before
        )

    def test_a_duplicate_is_read_in_arabic(self):
        """Le doublon se lit en arabe, sans parler d'un fichier, puisqu'une
        liste saisie à la main a le même motif."""
        self.env["res.lang"]._activate_lang("ar_001")
        listing = self._french_listing(lang="en_US")
        duplicate = listing.line_ids.filtered(
            lambda row: row.state == "rejected" and row.client_ref == "CLI-3"
        )
        self.assertEqual(
            duplicate.with_context(lang="ar_001").rejection_message,
            "تكرار: تكرار لسطر سابق في القائمة نفسها.",
        )
