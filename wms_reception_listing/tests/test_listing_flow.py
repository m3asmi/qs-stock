# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le listing de réception se mène jusqu'au bout par un utilisateur réel.

Chaque étape passe par les vraies vues (``Form``) et par un magasinier
(``stock.group_stock_user``), jamais par le superutilisateur : c'est ce
chemin que l'exploitant emprunte, et c'est lui qui bloquait.
"""

import base64
from datetime import date

from lxml import etree

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form
from odoo.tools import file_open

from .common import ReceptionListingCase, make_xlsx

SAMPLE = "wms_reception_listing/static/sample/exemple_listing_reception.xlsx"
HEADER = [
    "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc",
]


class TestListingFlow(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.operator = cls.env["res.users"].create(
            {
                "name": "Magasinier listing",
                "login": "listing_operator",
                "group_ids": [(6, 0, [cls.env.ref("stock.group_stock_user").id])],
            }
        )
        cls.op_env = cls.env(user=cls.operator)

    def _import_as_operator(self, rows=None, listing=None):
        if rows is None:
            with file_open(SAMPLE, "rb") as sample:
                content = base64.b64encode(sample.read()).decode()
            filename = "exemple_listing_reception.xlsx"
        else:
            content, filename = make_xlsx(rows), "listing.xlsx"
        # Le nom du fichier est posé par le widget de fichier, pas saisi.
        context = {"default_owner_id": self.owner.id, "default_filename": filename}
        if listing:
            context["default_target_listing_id"] = listing.id
        wizard = Form(
            self.op_env["wms.reception.listing.import"].with_context(**context)
        )
        wizard.file = content
        record = wizard.save()
        action = record.action_import()
        return self.op_env["wms.reception.listing"].browse(action["res_id"])

    def _sample_products(self):
        for code in ("SARD-10", "CREV-05"):
            self.env["product.product"].create(
                {
                    "name": code,
                    "default_code": code,
                    "is_storable": True,
                    "wms_zone_category_id": self.category.id,
                }
            )

    # ------------------------------------------------------------------
    # Blocage 1 : « Nouveau » sur la liste ne doit pas planter
    # ------------------------------------------------------------------
    def test_operator_creates_a_listing_from_its_form(self):
        form = Form(self.op_env["wms.reception.listing"])
        form.owner_id = self.owner
        listing = form.save()
        self.assertEqual(listing.state, "draft")

    def test_draft_listing_imports_its_file_in_place(self):
        """Le brouillon créé à la main reçoit son fichier : pas d'impasse."""
        self._sample_products()
        form = Form(self.op_env["wms.reception.listing"])
        form.owner_id = self.owner
        draft = form.save()
        action = draft.action_open_import_wizard()
        self.assertEqual(action["context"]["default_target_listing_id"], draft.id)
        listing = self._import_as_operator(listing=draft)
        self.assertEqual(listing, draft, "le fichier remplit ce listing-là")
        self.assertEqual(draft.state, "analyzed")
        self.assertEqual(len(draft.line_ids), 3)
        self.assertEqual(
            self.op_env["wms.reception.listing"].search_count(
                [("owner_id", "=", self.owner.id)]
            ),
            1,
            "aucun second listing n'est créé",
        )

    def test_target_listing_must_be_draft_and_same_client(self):
        self._sample_products()
        listing = self._import_as_operator()
        other = self.env["res.partner"].create({"name": "Autre client"})
        wizard = self.op_env["wms.reception.listing.import"].create(
            {
                "owner_id": other.id,
                "file": make_xlsx([HEADER]),
                "filename": "x.xlsx",
                "target_listing_id": listing.id,
            }
        )
        with self.assertRaises(UserError):
            wizard.action_import()

    # ------------------------------------------------------------------
    # Parcours complet : importer, corriger, requalifier, confirmer
    # ------------------------------------------------------------------
    def test_operator_runs_the_whole_listing(self):
        rows = [
            HEADER,
            ["F-1", "PA-001", "Produit A", 30, "PAL-F1", 30, "L-1", date(2027, 1, 31)],
            ["F-2", "ZZ-404", "Inconnu", 20, "PAL-F2", 20, "L-2", date(2027, 1, 31)],
        ]
        listing = self._import_as_operator(rows)
        self.assertEqual(listing.state, "analyzed")
        self.assertEqual(listing.rejected_count, 1)
        # La ligne rejetée se corrige dans le formulaire du listing.
        with Form(listing) as form:
            index = [line.state for line in listing.line_ids].index("rejected")
            with form.line_ids.edit(index) as line:
                line.product_ref = "PB-002"
        listing.action_requalify_rejected_lines()
        self.assertEqual(listing.rejected_count, 0)
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(listing.state, "confirmed")
        self.assertEqual(len(pallets), 2)
        self.assertTrue(listing.picking_id)
        self.assertEqual(len(pallets.package_id), 2, "un colis par palette")

    def test_confirmed_listing_keeps_its_file_and_reception_gets_a_copy(self):
        """Le fichier d'origine reste sur le listing confirmé, et la réception
        en montre une copie à ses lecteurs habituels (guide client, listing, étape 5).
        """
        self._sample_products()
        listing = self._import_as_operator()
        original = listing.raw_file.content
        listing.action_confirm()
        self.assertEqual(listing.state, "confirmed")
        # Relu depuis la base, comme au rechargement du formulaire.
        listing.invalidate_recordset(["raw_file"])
        self.assertTrue(listing.raw_file, "le listing garde son fichier d'origine")
        self.assertEqual(listing.raw_file.content, original)
        attachments = self.op_env["ir.attachment"].search(
            [
                ("res_model", "=", "stock.picking"),
                ("res_id", "=", listing.picking_id.id),
            ]
        )
        self.assertEqual(
            len(attachments), 1, "la réception montre le fichier dans ses pièces jointes"
        )
        self.assertFalse(attachments.res_field)
        self.assertEqual(attachments.name, "exemple_listing_reception.xlsx")
        self.assertEqual(attachments.raw.content, original, "le magasinier lit la copie")

    # ------------------------------------------------------------------
    # Réception annulée (décision du 11 octobre 2026)
    # ------------------------------------------------------------------
    def _confirmed_rows(self):
        return [
            HEADER,
            ["K-1", "PA-001", "Produit A", 30, "PAL-K1", 30, "L-K1", date(2027, 1, 31)],
            ["K-2", "PB-002", "Produit B", 20, "PAL-K2", 20, "L-K2", date(2027, 1, 31)],
        ]

    def _cancel_reception(self, listing):
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 2)
        self.op_env["stock.picking"].browse(listing.picking_id.id).action_cancel()
        self.assertEqual(listing.picking_id.state, "cancel")
        return pallets

    def test_cancelled_reception_cancels_its_listing(self):
        listing = self._import_as_operator(self._confirmed_rows())
        pallets = self._cancel_reception(listing)
        self.assertEqual(listing.state, "cancelled")
        self.assertEqual(set(listing.line_ids.mapped("state")), {"cancelled"})
        self.assertEqual(set(pallets.mapped("state")), {"cancelled"})
        notes = " ".join(str(body) for body in listing.message_ids.mapped("body"))
        for pallet in pallets:
            self.assertIn(pallet.name, notes, "la note nomme chaque palette annulée")
        listing.picking_id.action_cancel()
        self.assertEqual(
            len(listing.message_ids.filtered(lambda m: pallets[0].name in str(m.body))),
            1,
            "une réception déjà annulée n'est pas retraitée",
        )

    def test_reception_cancelled_through_its_moves_cancels_its_listing(self):
        """Toute annulation qui atteint la réception compte, pas seulement son
        bouton : ici ses mouvements, comme une annulation propagée."""
        listing = self._import_as_operator(self._confirmed_rows())
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        listing.picking_id.move_ids._action_cancel()
        self.assertEqual(listing.picking_id.state, "cancel")
        self.assertEqual(listing.state, "cancelled")
        self.assertEqual(set(listing.line_ids.mapped("state")), {"cancelled"})
        self.assertEqual(set(pallets.mapped("state")), {"cancelled"})
        listing.picking_id.action_cancel()
        self.assertEqual(
            len(listing.message_ids.filtered(lambda m: pallets[0].name in str(m.body))),
            1,
            "la suite d'une annulation ne se rejoue pas",
        )

    def test_cancelled_goods_can_be_announced_again(self):
        self._cancel_reception(self._import_as_operator(self._confirmed_rows()))
        again = self._import_as_operator(self._confirmed_rows())
        self.assertEqual(again.rejected_count, 0, "plus aucun doublon")
        again.action_confirm()
        self.assertEqual(again.state, "confirmed")
        self.assertEqual(len(again.line_ids.pallet_id), 2)

    # ------------------------------------------------------------------
    # Guidage du formulaire
    # ------------------------------------------------------------------
    def _form_arch(self):
        return etree.fromstring(
            self.op_env["wms.reception.listing"].get_view(view_type="form")["arch"]
        )

    def test_next_step_banner_for_every_state(self):
        banners = self._form_arch().xpath(
            "//div[@role='status'][contains(@class, 'wms_listing_next_step')]"
        )
        conditions = " ".join(banner.get("invisible", "") for banner in banners)
        for state in ("draft", "analyzed", "confirmed"):
            self.assertIn(state, conditions, "un bandeau pour l'état %s" % state)

    def test_one_primary_button_per_state(self):
        header = self._form_arch().xpath("//header")[0]
        primaries = header.xpath("button[contains(@class, 'btn-primary')]")
        names = {button.get("name") for button in primaries}
        self.assertEqual(
            names,
            {
                "action_open_import_wizard",
                "action_finish_manual_entry",
                "action_requalify_rejected_lines",
                "action_confirm",
                "action_open_reception",
            },
        )
        # Aucune paire de boutons principaux n'est visible ensemble : chaque
        # condition exclut les autres (état, lignes saisies ou non, lignes
        # rejetées ou non). test_manual_entry les évalue situation par situation.
        conditions = {b.get("name"): b.get("invisible") for b in primaries}
        self.assertIn("line_ids", conditions["action_open_import_wizard"])
        self.assertIn("line_ids", conditions["action_finish_manual_entry"])
        self.assertIn("rejected_count", conditions["action_requalify_rejected_lines"])
        self.assertIn("rejected_count", conditions["action_confirm"])

    def test_smart_buttons_and_rejected_lines_first(self):
        arch = self._form_arch()
        box = arch.xpath("//div[@name='button_box']")[0]
        names = {button.get("name") for button in box.xpath(".//button")}
        self.assertTrue(
            {"action_open_reception", "action_open_pallets", "action_open_rejected_lines"}
            <= names
        )
        pages = arch.xpath("//notebook/page")
        self.assertEqual(pages[0].get("name"), "rejected_lines", "à corriger d'abord")
        self.assertTrue(pages[0].xpath(".//field[@name='rejection_message']"))

    def test_rejected_lines_button_opens_them(self):
        rows = [
            HEADER,
            ["R-1", "ZZ-404", "Inconnu", 20, "PAL-R1", 20, "L-2", date(2027, 1, 31)],
        ]
        listing = self._import_as_operator(rows)
        action = listing.action_open_rejected_lines()
        lines = self.op_env[action["res_model"]].search(action["domain"])
        self.assertEqual(lines, listing.line_ids.filtered(lambda row: row.state == "rejected"))

    def test_concurrent_edit_gets_a_readable_message(self):
        from unittest.mock import patch

        from odoo.exceptions import LockError

        listing = self._import_as_operator(
            [HEADER, ["C-1", "PA-001", "Produit A", 30, "PAL-C1", 30, "L-1", date(2027, 1, 31)]]
        )
        Listing = type(self.env["wms.reception.listing"])
        with patch.object(
            Listing, "lock_for_update", side_effect=LockError("Cannot grab a lock on records")
        ):
            with self.assertRaises(LockError) as caught:
                listing.action_confirm()
        self.assertIn(listing.name, str(caught.exception))
        self.assertNotIn("Cannot grab", str(caught.exception))
        self.assertEqual(listing.state, "analyzed")

    # ------------------------------------------------------------------
    # Valeur déclarée saisie sur le listing (recette client du 29 octobre
    # 2026, REC-00008) : un fichier sans valeur se complète avant
    # « Confirmer », une fois par ligne, et la valeur suit sans ressaisie.
    # ------------------------------------------------------------------
    def _unvalued_listing(self):
        listing = self._import_as_operator(
            [
                HEADER,
                ["V-1", "PA-001", "Produit A", 30, "PAL-V1", 30, "L-1", date(2027, 1, 31)],
                ["V-2", "PB-002", "Produit B", 20, "PAL-V2", 20, "L-2", date(2027, 1, 31)],
            ]
        )
        self.assertEqual(listing.state, "analyzed")
        self.assertEqual(listing.line_ids.mapped("state"), ["valid", "valid"])
        self.assertEqual(listing.line_ids.mapped("declared_value"), [0.0, 0.0])
        return listing

    def _refused(self, line, vals, error=AccessError):
        try:
            line.write(vals)
        except error:
            return True
        return False

    def test_declared_value_typed_on_the_listing_follows_to_the_reception(self):
        listing = self._unvalued_listing()
        with Form(listing) as form:
            for index in range(len(listing.line_ids)):
                with form.line_ids.edit(index) as line:
                    line.declared_value = 50000.0
        self.assertEqual(listing.line_ids.mapped("declared_value"), [50000.0, 50000.0])
        listing.action_confirm()
        pallets = listing.line_ids.pallet_id
        self.assertEqual(len(pallets), 2)
        self.assertEqual(pallets.mapped("declared_value"), [50000.0, 50000.0])
        picking = listing.picking_id
        if "wms_valeur_declaree" not in picking._fields:
            self.skipTest("wms_reception_valuation n'est pas installé")
        self.assertEqual(picking.wms_valeur_declaree, 100000.0)

    def test_a_valid_line_takes_only_its_declared_value(self):
        listing = self._unvalued_listing()
        line = listing.line_ids[:1]
        line.write({"declared_value": 1000.0})
        self.assertEqual(line.declared_value, 1000.0)
        self.assertTrue(self._refused(line, {"quantity": 99}))
        self.assertTrue(self._refused(line, {"declared_value": 5.0, "quantity": 99}))
        self.assertTrue(
            self._refused(line, {"declared_value": -1.0}, error=ValidationError)
        )
        line.invalidate_recordset()
        self.assertEqual(line.quantity, 30)
        self.assertEqual(line.declared_value, 1000.0)

    def test_confirmed_listing_keeps_its_declared_values(self):
        listing = self._unvalued_listing()
        line = listing.line_ids[:1]
        line.write({"declared_value": 1000.0})
        listing.action_confirm()
        self.assertEqual(line.state, "imported")
        self.assertTrue(self._refused(line, {"declared_value": 2000.0}))
        line.invalidate_recordset()
        self.assertEqual(line.declared_value, 1000.0)

    def test_listing_shows_and_totals_the_declared_value(self):
        arch = self._form_arch()
        for page in ("rejected_lines", "lines"):
            field = arch.xpath("//page[@name='%s']//list/field[@name='declared_value']" % page)
            self.assertEqual(len(field), 1, page)
            self.assertTrue(field[0].get("sum"), page)
            self.assertTrue(
                arch.xpath("//page[@name='%s']//form//field[@name='declared_value']" % page),
                page,
            )
        Line = self.op_env["wms.reception.listing.line"]
        for view_type in ("list", "form"):
            arch = etree.fromstring(Line.get_view(view_type=view_type)["arch"])
            self.assertTrue(arch.xpath("//field[@name='declared_value']"), view_type)
