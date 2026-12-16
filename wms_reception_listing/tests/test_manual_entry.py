# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Un listing se remplit à la main, ligne à ligne, sans fichier.

Décision de Rachid du 8 octobre 2026 : un client n'envoie pas toujours de
fichier. La saisie suit le circuit de l'import — mêmes règles de
qualification, puis correction, requalification et confirmation — et reste
ouverte à qui peut importer (utilisateur du stock) ; la finance lit.
"""

from datetime import date

from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form
from odoo.tests.common import tagged
from odoo.tools.safe_eval import safe_eval

from ..models.security import SERVER_GUARD_CONTEXT_KEY
from .common import ReceptionListingCase, make_csv

# Les colonnes saisies, et leur en-tête dans un fichier. Une ligne de test
# plus courte laisse les dernières colonnes vides (dimensions).
COLUMNS = (
    "client_ref", "product_ref", "quantity", "pallet_ref",
    "cartons_per_pallet", "lot_name", "expiry_date", "dimension_name",
)
HEADER = [
    "client_ref", "product_ref", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc", "dimensions",
]
# Colonnes que la fenêtre de saisie ne montre plus (demande du client : un seul
# champ de quantité) ; le test les pose sur l'assistant enregistré.
NOT_IN_FORM = ("cartons_per_pallet",)
DLC = date(2027, 1, 31)
# Le verdict de la qualification et ce que la ligne garde de la saisie.
VERDICT = (
    "sequence", "state", "rejection_reason", "missing_lot", "missing_dlc",
    "product_id", "client_ref", "product_ref", "quantity", "pallet_ref",
    "cartons_per_pallet", "lot_name", "expiry_date", "dimension_name",
)
COUNTERS = (
    "valid_count", "rejected_count", "missing_data_count", "duplicate_count",
    "unknown_product_count", "inconsistent_count", "missing_dlc_count",
    "missing_lot_count",
)


@tagged("post_install", "-at_install")
class TestListingManualEntry(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = cls.env["res.users"].create({
            "name": "Magasinier saisie",
            "login": "listing_manual_operator",
            "group_ids": [Command.set(cls.env.ref("stock.group_stock_user").ids)],
        })
        cls.finance = cls.env["res.users"].create({
            "name": "Finance listing",
            "login": "listing_manual_finance",
            "group_ids": [Command.set([
                cls.env.ref("base.group_user").id,
                cls.env.ref("wms_security.group_finance").id,
            ])],
        })
        cls.op_env = cls.env(user=cls.operator)
        cls.other_owner = cls.env["res.partner"].create({"name": "Autre client"})

    # ------------------------------------------------------------------
    # Outils : saisir comme l'opérateur, importer les mêmes lignes
    # ------------------------------------------------------------------
    def _draft(self, owner=None):
        form = Form(self.op_env["wms.reception.listing"])
        form.owner_id = owner or self.owner
        return form.save()

    def _enter(self, listing, row):
        """Saisir une ligne par le bouton du listing, dans sa fenêtre."""
        action = listing.action_open_line_add_wizard()
        wizard = Form(
            listing.env[action["res_model"]].with_context(**action["context"])
        )
        hidden = {}
        for field, value in zip(COLUMNS, row):
            if value in (None, ""):
                continue
            if field in NOT_IN_FORM:
                hidden[field] = value
            else:
                wizard[field] = value
        record = wizard.save()
        if hidden:
            record.write(hidden)
        return record.action_add()

    def _import_rows(self, rows, owner=None, listing=None):
        values = {
            "owner_id": (owner or self.owner).id,
            "file": make_csv([HEADER] + [list(row) for row in rows]),
            "filename": "listing.csv",
        }
        if listing:
            values["target_listing_id"] = listing.id
        wizard = self.op_env["wms.reception.listing.import"].create(values)
        wizard.action_import()
        return wizard.listing_id

    def _verdicts(self, listing):
        return [
            {field: line[field] for field in VERDICT}
            for line in listing.line_ids.sorted("sequence")
        ]

    def _materialized(self, listing):
        """Ce que la confirmation a créé, sans ce qui nomme le client."""
        picking = listing.picking_id
        return {
            "picking": (
                picking.picking_type_id,
                picking.state,
                picking.partner_id == listing.owner_id,
                picking.owner_id == listing.owner_id,
                picking.origin == listing.name,
            ),
            "pallets": sorted(
                (
                    pallet.client_ref,
                    pallet.product_id.default_code,
                    pallet.carton_qty,
                    pallet.owner_id == listing.owner_id,
                    pallet.package_id.name == pallet.name,
                    tuple(sorted(
                        (lot.lot_id.name or "", str(lot.expiry_date or ""), lot.carton_qty)
                        for lot in pallet.lot_line_ids
                    )),
                )
                for pallet in listing.line_ids.pallet_id
            ),
            "moves": sorted(
                (
                    move.product_id.default_code,
                    move.product_uom_qty,
                    move.wms_announced_lot_id.name or "",
                )
                for move in picking.move_ids
            ),
        }

    # ------------------------------------------------------------------
    # Saisie : des lignes qualifiées, le listing reste brouillon
    # ------------------------------------------------------------------
    def test_operator_enters_lines_by_hand_in_a_draft(self):
        listing = self._draft()
        self._enter(listing, ("M-1", "PA-001", 10, "PAL-M1", 10, "LOT-M1", DLC))
        self._enter(listing, ("M-2", "ZZ-404", 5, "PAL-M2", 5, "LOT-M2", DLC))

        self.assertEqual(listing.state, "draft", "la saisie n'est pas terminée")
        self.assertFalse(listing.raw_file)
        self.assertFalse(listing.filename)
        lines = listing.line_ids.sorted("sequence")
        self.assertRecordValues(lines, [
            {
                "sequence": 1, "state": "valid", "product_id": self.product_a.id,
                "quantity": 10, "missing_lot": False, "missing_dlc": False,
            },
            {
                "sequence": 2, "state": "rejected", "product_id": False,
                "quantity": 5, "missing_lot": False, "missing_dlc": False,
            },
        ])
        self.assertFalse(lines[0].rejection_reason)
        self.assertTrue(lines[1].rejection_reason.startswith("unknown_product:"))
        self.assertEqual(listing.valid_count, 1)
        self.assertEqual(listing.unknown_product_count, 1)

    def test_manual_lines_get_the_verdicts_of_the_same_imported_rows(self):
        # Une ligne déjà importée chez ce client : le doublon contre la base.
        self._import_rows(
            [("M-DB", "PA-001", 3, "PAL-DB", 3, "LOT-DB", DLC)]
        ).action_confirm()
        rows = [
            ("M-1", "PA-001", 10, "PAL-M1", 10, "LOT-M1", DLC, "120x80x150"),  # valide
            ("M-2", "ZZ-404", 5, "PAL-M2", 5, "LOT-M2", DLC, "80x60"),  # article inconnu
            ("M-3", "PB-002", 8, "PAL-M3", 8, "", DLC, " 100x120 "),    # lot manquant
            ("M-4", "PB-002", 4, "PAL-M4", 4, "LOT-M4", None),      # DLC manquante
            (" m-1", "PA-001", 10, "PAL-M1", 10, "lot-m1 ", DLC),   # doublon du listing
            ("M-DB", "PA-001", 3, "PAL-DB", 3, "LOT-DB", DLC),      # déjà importée
            ("M-DB", "PA-001", 3, "PAL-DB", 3, "LOT-DB", DLC),      # doublon de la précédente
            ("", "PA-001", 2, "PAL-M8", 2, "LOT-M8", DLC),          # référence client manquante
            ("M-9", "PA-001", 5, "PAL-MIX", 10, "LOT-M9", DLC),     # palette à deux articles
            ("M-10", "PB-002", 5, "PAL-MIX", 10, "LOT-M10", DLC),
        ]
        manual = self._draft()
        for row in rows:
            self._enter(manual, row)
        manual.action_finish_manual_entry()
        imported = self._import_rows(rows)

        self.assertEqual((manual.state, imported.state), ("analyzed", "analyzed"))
        self.assertEqual(self._verdicts(manual), self._verdicts(imported))
        for counter in COUNTERS:
            self.assertEqual(manual[counter], imported[counter], counter)
        # Chaque cas est bien là : la comparaison ne porte pas sur du vide.
        categories = [
            (reason or "valid").split(":")[0]
            for reason in manual.line_ids.sorted("sequence").mapped("rejection_reason")
        ]
        self.assertEqual(categories, [
            "valid", "unknown_product", "valid", "valid", "duplicate",
            "duplicate", "duplicate", "missing", "inconsistent", "inconsistent",
        ])
        self.assertEqual(manual.missing_lot_count, 1)
        self.assertEqual(manual.missing_dlc_count, 1)
        self.assertEqual(
            [dim or "" for dim in manual.line_ids.sorted("sequence")[:4].mapped("dimension_name")],
            ["120x80x150", "80x60", "100x120", ""],
            "les dimensions saisies sont lues comme la colonne du fichier",
        )

    # ------------------------------------------------------------------
    # La saisie est le seul chemin manuel, et il est qualifié
    # ------------------------------------------------------------------
    def test_lines_cannot_be_created_outside_the_manual_entry(self):
        listing = self._draft()
        values = {"client_ref": "C-ORM", "product_ref": "PA-001", "quantity": 1}
        Line = self.op_env["wms.reception.listing.line"]
        with self.assertRaises(AccessError):
            Line.create(dict(values, listing_id=listing.id))
        with self.assertRaises(AccessError):
            Line.create(dict(
                values, listing_id=listing.id, state="valid", product_id=self.product_a.id,
            ))
        for forged_guard in (True, "SERVER_GUARD"):
            with self.assertRaises(AccessError):
                Line.with_context(**{SERVER_GUARD_CONTEXT_KEY: forged_guard}).create(
                    dict(values, listing_id=listing.id)
                )
        with self.assertRaises(AccessError):
            listing.write({"line_ids": [Command.create(values)]})
        self.assertFalse(listing.line_ids)

        # Une ligne saisie reste gérée par le serveur, comme une ligne importée.
        self._enter(listing, ("C-1", "ZZ-404", 1, "", 0, "", None))
        line = listing.line_ids
        self.assertEqual(line.state, "rejected")
        with self.assertRaises(AccessError):
            line.write({"state": "valid"})
        with self.assertRaises(AccessError):
            line.unlink()

    def test_entry_is_open_only_on_a_draft(self):
        listing = self._draft()
        with self.assertRaises(UserError):
            listing.action_finish_manual_entry()
        with self.assertRaises(UserError):
            self._enter(listing, ("", "", None, "", None, "", None))
        # La borne de cellule du fichier (INV-055) vaut pour une ligne saisie.
        with self.assertRaises(UserError):
            self._enter(listing, ("C" * 4097, "PA-001", 1, "", 0, "LOT-1", DLC))
        self.assertFalse(listing.line_ids, "ni ligne vide ni cellule hors borne")

        self._enter(listing, ("C-1", "PA-001", 1, "", 0, "LOT-1", DLC))
        listing.action_finish_manual_entry()
        with self.assertRaises(UserError):
            self._enter(listing, ("C-2", "PA-001", 1, "", 0, "LOT-2", DLC))
        with self.assertRaises(UserError):
            listing.action_finish_manual_entry()
        self.assertEqual(len(listing.line_ids), 1)

    def test_a_listing_is_either_imported_or_filled_by_hand(self):
        listing = self._draft()
        self._enter(listing, ("C-1", "PA-001", 1, "", 0, "LOT-1", DLC))
        with self.assertRaises(UserError):
            self._import_rows([("C-2", "PA-001", 1, "", 0, "LOT-2", DLC)], listing=listing)
        self.assertEqual(listing.state, "draft")
        self.assertEqual(len(listing.line_ids), 1)

        imported = self._import_rows([("C-3", "PA-001", 1, "", 0, "LOT-3", DLC)])
        with self.assertRaises(UserError):
            self._enter(imported, ("C-4", "PA-001", 1, "", 0, "LOT-4", DLC))
        self.assertEqual(len(imported.line_ids), 1)

    def test_client_and_company_are_fixed_once_a_line_is_entered(self):
        """Les lignes sont qualifiées pour ce client et cette société.

        La clé de doublon porte le client, et les doublons déjà importés se
        cherchent chez lui : changer l'un ou l'autre après la première ligne
        laisserait des verdicts calculés pour un autre.
        """
        listing = self._draft()
        listing.write({"owner_id": self.other_owner.id})
        listing.write({"owner_id": self.owner.id})
        self.assertFalse(Form(listing)._get_modifier("owner_id", "readonly"),
                         "sans ligne, le client se corrige encore")
        self._enter(listing, ("C-1", "PA-001", 1, "PAL-1", 0, "LOT-1", DLC))
        self._enter(listing, ("C-1", "PA-001", 1, "PAL-1", 0, "LOT-1", DLC))
        verdicts = self._verdicts(listing)
        self.assertEqual([line["state"] for line in verdicts], ["valid", "rejected"])

        # Une société que l'opérateur a le droit d'utiliser : seule la règle
        # des lignes peut refuser.
        other_company = self.env["res.company"].create({"name": "Autre société"})
        self.operator.company_ids |= other_company
        companies = listing.with_context(
            allowed_company_ids=[listing.company_id.id, other_company.id]
        )
        for values, target in (
            ({"owner_id": self.other_owner.id}, listing),
            ({"company_id": other_company.id}, companies),
            ({"filename": "listing.csv"}, listing),
        ):
            with self.assertRaises(AccessError, msg=str(values)):
                target.write(values)
        self.assertEqual(listing.owner_id, self.owner)
        self.assertEqual(listing.company_id, self.env.company)
        self.assertEqual(self._verdicts(listing), verdicts)
        self.assertTrue(Form(listing)._get_modifier("owner_id", "readonly"))

    def test_entry_stops_at_the_import_line_limit(self):
        self._set_param("wms_reception_listing.max_lines", 2)
        rows = [("C-%s" % index, "PA-001", 1, "", 0, "LOT-%s" % index, DLC) for index in range(3)]
        listing = self._draft()
        self._enter(listing, rows[0])
        self._enter(listing, rows[1])
        with self.assertRaises(UserError):
            self._enter(listing, rows[2])
        self.assertEqual(len(listing.line_ids), 2)
        # Les mêmes trois lignes dans un fichier : la même borne refuse.
        with self.assertRaises(UserError):
            self._import_rows(rows)

    # ------------------------------------------------------------------
    # Fin de la saisie, correction, confirmation : le circuit de l'import
    # ------------------------------------------------------------------
    def test_finished_entry_is_confirmed_like_an_import(self):
        rows = [
            ("F-1", "PA-001", 10, "PAL-F1", 10, "LOT-F1", DLC),
            ("F-2", "PA-001", 5, "PAL-F2", 10, "LOT-F2", DLC),
            ("F-3", "PA-001", 5, "PAL-F2", 10, "LOT-F3", date(2027, 2, 28)),
            ("F-4", "PB-002", 7, "", 0, "", None),
        ]
        # PAL-F2 porte deux lots : la société accepte les palettes multi-lots.
        self.env.company.wms_accept_multi_lot_pallet = True
        manual = self._draft()
        for row in rows:
            self._enter(manual, row)
        manual.action_finish_manual_entry()
        self.assertEqual(manual.state, "analyzed")
        manual.action_confirm()
        pallets = manual.line_ids.pallet_id
        # Le même fichier pour un autre client : aucune ligne n'est un doublon.
        imported = self._import_rows(rows, owner=self.other_owner)
        imported.action_confirm()

        self.assertEqual(manual.state, "confirmed")
        self.assertEqual(manual.picking_id.owner_id, self.owner)
        self.assertEqual(manual.picking_id.partner_id, self.owner)
        self.assertEqual(len(pallets), 3)
        self.assertEqual(len(pallets.package_id), 3, "un colis par palette")
        for pallet in pallets:
            self.assertEqual(pallet.package_id.name, pallet.name)
        self.assertEqual(sum(manual.picking_id.move_ids.mapped("product_uom_qty")), 27)
        self.assertEqual(self._materialized(manual), self._materialized(imported))

    def test_rejected_manual_line_is_corrected_then_confirmed(self):
        listing = self._draft()
        self._enter(listing, ("R-1", "PA-001", 6, "PAL-R1", 6, "LOT-R1", DLC))
        self._enter(listing, ("R-2", "ZZ-404", 4, "PAL-R2", 4, "LOT-R2", DLC))
        listing.action_finish_manual_entry()
        self.assertEqual(listing.rejected_count, 1)
        with Form(listing) as form:
            index = [line.state for line in listing.line_ids].index("rejected")
            with form.line_ids.edit(index) as line:
                line.product_ref = "PB-002"
        listing.action_requalify_rejected_lines()
        self.assertEqual(listing.rejected_count, 0)
        listing.action_confirm()
        self.assertEqual(len(listing.line_ids.pallet_id), 2)
        self.assertEqual(listing.imported_count, 2)

    def test_manual_multi_lot_pallet_follows_the_company_setting(self):
        """Saisie et requalification suivent le réglage, comme l'import."""
        listing = self._draft()
        self._enter(listing, ("ML-1", "PA-001", 5, "PAL-ML", 10, "LOT-1", DLC))
        self._enter(listing, ("ML-2", "PA-001", 5, "PAL-ML", 10, "LOT-2", DLC))
        self._enter(listing, ("SL-1", "PA-001", 6, "PAL-SL", 6, "LOT-3", DLC))
        listing.action_finish_manual_entry()
        self.assertEqual(listing.inconsistent_count, 2)
        self.assertEqual(listing.valid_count, 1)
        rejected = listing.line_ids.filtered(lambda line: line.state == "rejected")
        self.assertTrue(
            all(r.startswith("inconsistent: ") for r in rejected.mapped("rejection_reason"))
        )

        # Requalifiées sans correction, les lignes restent rejetées.
        listing.action_requalify_rejected_lines()
        self.assertEqual(listing.inconsistent_count, 2)

        # Le réglage activé (par l'administrateur), la requalification les regroupe.
        self.env["res.company"].browse(listing.company_id.id).wms_accept_multi_lot_pallet = True
        listing.action_requalify_rejected_lines()
        self.assertEqual(listing.rejected_count, 0)
        listing.action_confirm()
        pallet = listing.line_ids.filtered(lambda row: row.pallet_ref == "PAL-ML").pallet_id
        self.assertEqual(len(pallet), 1)
        self.assertEqual(len(pallet.lot_line_ids), 2)

    def test_corrected_lot_makes_a_single_lot_pallet_valid(self):
        listing = self._draft()
        self._enter(listing, ("ML-1", "PA-001", 5, "PAL-ML", 10, "LOT-1", DLC))
        self._enter(listing, ("ML-2", "PA-001", 5, "PAL-ML", 10, "LOT-2", DLC))
        listing.action_finish_manual_entry()
        self.assertEqual(listing.inconsistent_count, 2)
        with Form(listing) as form:
            with form.line_ids.edit(1) as line:
                line.lot_name = "LOT-1"
        listing.action_requalify_rejected_lines()
        self.assertEqual(listing.rejected_count, 0)
        listing.action_confirm()
        pallet = listing.line_ids.pallet_id
        self.assertEqual(len(pallet), 1)
        self.assertEqual(pallet.lot_line_ids.lot_id.name, "LOT-1")
        self.assertEqual(pallet.lot_line_ids.carton_qty, 10)

    # ------------------------------------------------------------------
    # Droits : ceux de l'import ; la finance lit
    # ------------------------------------------------------------------
    def test_finance_cannot_enter_a_line(self):
        listing = self._draft()
        self._enter(listing, ("C-1", "PA-001", 1, "", 0, "LOT-1", DLC))
        fin_env = self.env(user=self.finance)
        fin_listing = listing.with_env(fin_env)
        self.assertEqual(fin_listing.line_ids.mapped("client_ref"), ["C-1"], "la finance lit")

        with self.assertRaises(AccessError):
            fin_env["wms.reception.listing.line.add"].create({
                "listing_id": listing.id,
                "client_ref": "C-2",
                "product_ref": "PA-001",
                "quantity": 1,
            })
        with self.assertRaises(AccessError):
            fin_listing.action_finish_manual_entry()
        with self.assertRaises(AccessError):
            fin_env["wms.reception.listing.import"].create({
                "owner_id": self.owner.id,
                "file": make_csv([HEADER]),
                "filename": "listing.csv",
            })
        self.assertEqual(listing.state, "draft")
        self.assertEqual(len(listing.line_ids), 1)
        arch = etree.fromstring(
            fin_env["wms.reception.listing"].get_view(view_type="form")["arch"]
        )
        for name in ("action_open_line_add_wizard", "action_finish_manual_entry"):
            self.assertFalse(arch.xpath("//button[@name='%s']" % name), name)

    # ------------------------------------------------------------------
    # Formulaire : un seul bouton principal par situation, sans fichier
    # ------------------------------------------------------------------
    def test_cartons_per_pallet_only_in_optional_list_columns(self):
        """Demande du client : « Cartons par palette » quitte les formulaires de
        saisie et de ligne ; il reste une colonne optionnelle des listes."""
        def arch(model, view_type, view=None):
            view_id = self.env.ref(view).id if view else None
            return etree.fromstring(
                self.op_env[model].get_view(view_id, view_type=view_type)["arch"]
            )

        def shown(node):
            # Après get_view, un invisible="1" reste un attribut à évaluer.
            invisible = node.get("invisible") or "False"
            return invisible not in ("1", "True")

        listing_form = arch("wms.reception.listing", "form")
        forms = {
            "add a line": arch("wms.reception.listing.line.add", "form"),
            "line form": arch(
                "wms.reception.listing.line", "form",
                "wms_reception_listing.wms_reception_listing_line_view_form",
            ),
            "inline rejected lines": listing_form.xpath(
                "//field[@name='rejected_line_ids']/form")[0],
            "inline lines": listing_form.xpath("//field[@name='line_ids']/form")[0],
        }
        for name, form in forms.items():
            nodes = form.xpath(".//field[@name='cartons_per_pallet']")
            self.assertFalse([node for node in nodes if shown(node)], name)

        lists = (
            listing_form.xpath("//field[@name='rejected_line_ids']/list")[0],
            listing_form.xpath("//field[@name='line_ids']/list")[0],
            arch("wms.reception.listing.line", "list",
                 "wms_reception_listing.wms_reception_listing_line_view_list"),
        )
        for columns in lists:
            node = columns.xpath(".//field[@name='cartons_per_pallet']")
            self.assertEqual(len(node), 1)
            self.assertEqual(node[0].get("optional"), "hide")

    def test_form_offers_the_manual_entry_in_draft(self):
        arch = etree.fromstring(
            self.op_env["wms.reception.listing"].get_view(view_type="form")["arch"]
        )
        buttons = arch.xpath("//header/button")

        def shown(values, primary=False):
            return {
                button.get("name")
                for button in buttons
                if (not primary or "btn-primary" in (button.get("class") or ""))
                and not safe_eval(button.get("invisible") or "False", dict(values))
            }

        draft = {"state": "draft", "line_ids": [], "rejected_count": 0, "picking_id": False}
        filled = dict(draft, line_ids=[1])
        situations = {
            "empty draft": (draft, "action_open_import_wizard"),
            "draft filled by hand": (filled, "action_finish_manual_entry"),
            "with a rejected line": (dict(filled, rejected_count=1), "action_finish_manual_entry"),
            "analyzed": (dict(filled, state="analyzed"), "action_confirm"),
            "analyzed, rejections": (
                dict(filled, state="analyzed", rejected_count=1),
                "action_requalify_rejected_lines",
            ),
            "confirmed": (dict(filled, state="confirmed", picking_id=1), "action_open_reception"),
        }
        for situation, (values, primary) in situations.items():
            self.assertEqual(shown(values, primary=True), {primary}, situation)
            self.assertEqual(
                "action_open_line_add_wizard" in shown(values),
                values["state"] == "draft",
                situation,
            )
        self.assertNotIn("action_open_import_wizard", shown(filled), "pas d'import après saisie")

        raw_file = arch.xpath("//field[@name='raw_file']")[0]
        self.assertTrue(safe_eval(raw_file.get("invisible"), {"raw_file": False}),
                        "sans fichier, pas de fichier d'origine")
        self.assertFalse(safe_eval(raw_file.get("invisible"), {"raw_file": "1.2 Kb"}))
