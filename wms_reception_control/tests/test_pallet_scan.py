# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Scanner l'étiquette d'une palette ouvre sa ligne de contrôle (tâche 523).

Le code-barres d'une palette est toujours sa référence
(``wms.pallet._generate_pallet_barcode``) : sur la fiche mobile, le
contrôleur scanne l'étiquette au lieu de chercher la ligne à la main. Une
palette d'une autre fiche est refusée en nommant cette fiche ; un code
inconnu est refusé sans rien ouvrir.
"""

import json
from datetime import date

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import TransactionCase

from ..models.reception_control_interface import (
    SERVER_GUARD,
    SERVER_GUARD_CONTEXT_KEY,
)


class PalletScanFixture:
    @classmethod
    def _setup_fixture(cls):
        cls.owner = cls.env["res.partner"].create({"name": "Scan Client"})
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Scan Category", "code": "SCAN_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Scan Product",
                "is_storable": True,
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.control = cls._make_control()
        cls.other_control = cls._make_control()
        cls.line = cls._add_line(cls.control)
        cls.second_line = cls._add_line(cls.control)
        cls.other_line = cls._add_line(cls.other_control)

    @classmethod
    def _make_control(cls):
        vals = {
            "picking_type_id": cls.env.ref("stock.warehouse0").in_type_id.id,
            "location_id": cls.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": cls.env.ref("stock.stock_location_stock").id,
            "owner_id": cls.owner.id,
        }
        if "wms_valeur_declaree" in cls.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 100.0
        picking = cls.env["stock.picking"].create(vals)
        return cls.env["wms.reception.control"].create(
            {"picking_id": picking.id, "owner_id": cls.owner.id}
        )

    @classmethod
    def _make_pallet(cls):
        return cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": cls.category.id,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "carton_qty": 10,
                "declared_value": 100.0,
            }
        )

    @classmethod
    def _add_line(cls, control, pallet=None):
        return cls.env["wms.reception.control.line"].create(
            {
                "control_id": control.id,
                "pallet_id": (pallet or cls._make_pallet()).id,
                "product_id": cls.product.id,
                "quantity": 10,
                "uom_id": cls.product.uom_id.id,
                "carton_qty": 10,
                "expiry_date": date(2027, 12, 31),
            }
        )


@tagged("post_install", "-at_install")
class TestPalletScan(PalletScanFixture, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()

    def _scan(self, control, code):
        return control.action_open_scanned_pallet(code)

    def test_barcode_is_the_pallet_reference(self):
        pallet = self.line.pallet_id
        self.assertEqual(pallet.barcode, pallet.name)

    def test_scan_of_a_pallet_of_this_sheet_opens_its_line(self):
        action = self._scan(self.control, self.second_line.pallet_id.barcode)
        self.assertEqual(action["type"], "ir.actions.act_window")
        self.assertEqual(action["res_model"], "wms.reception.control.line")
        self.assertEqual(action["res_id"], self.second_line.id)
        self.assertEqual(
            action["views"],
            [(self.env.ref("wms_reception_control.wms_reception_control_line_form").id,
              "form")],
        )

    def test_scan_ignores_surrounding_blanks(self):
        action = self._scan(self.control, "  %s\n" % self.line.pallet_id.barcode)
        self.assertEqual(action["res_id"], self.line.id)

    def test_pallet_with_several_lines_on_the_sheet_opens_them_all(self):
        """Une palette multi-lots a une ligne par lot sur la même fiche."""
        self.env.company.wms_accept_multi_lot_pallet = True
        pallet = self._make_pallet()
        allocations = self.env["wms.pallet.lot"].create(
            [
                {"pallet_id": pallet.id, "carton_qty": cartons, "expiry_date": expiry}
                for cartons, expiry in ((4, date(2027, 6, 30)), (6, date(2027, 9, 30)))
            ]
        )
        lines = self.env["wms.reception.control.line"].create(
            [
                {
                    "control_id": self.control.id,
                    "pallet_id": pallet.id,
                    "pallet_lot_id": allocation.id,
                    "product_id": self.product.id,
                    "quantity": allocation.carton_qty,
                    "uom_id": self.product.uom_id.id,
                    "carton_qty": allocation.carton_qty,
                }
                for allocation in allocations
            ]
        )
        action = self._scan(self.control, pallet.barcode)
        self.assertEqual(action["res_model"], "wms.reception.control.line")
        [(field, operator, ids)] = action["domain"]
        self.assertEqual((field, operator), ("id", "in"))
        self.assertCountEqual(ids, lines.ids)
        self.assertNotIn("res_id", action)
        line_list = self.env.ref("wms_reception_control.wms_reception_control_line_list")
        self.assertEqual(action["views"][0], (line_list.id, "list"))

    def test_the_line_list_tells_the_lots_apart_on_a_phone(self):
        """Sans vue liste du modèle, Odoo générait une liste du seul
        identifiant : les lignes d'une palette multi-lots se confondaient.
        La liste montre, comme celle de la fiche mobile, le lot de palette,
        les cartons, la DLC et le statut ; le reste en colonnes optionnelles.
        Elle ne crée pas de ligne : une ligne naît sur sa fiche."""
        line_list = self.env.ref("wms_reception_control.wms_reception_control_line_list")
        Line = self.env["wms.reception.control.line"]
        arch = etree.fromstring(Line.get_view(line_list.id, "list")["arch"])
        self.assertEqual(arch.get("create"), "0")
        visible = [
            node.get("name")
            for node in arch.xpath("/list/field")
            if node.get("optional") != "hide"
        ]
        self.assertEqual(
            visible, ["pallet_lot_id", "carton_qty", "expiry_date", "line_status"]
        )

    def test_the_default_line_list_is_not_the_scan_list(self):
        """La liste du scan reste propre au scan (tâche 525) : la liste par
        défaut des lignes est une liste simple, celle de toute action qui ne
        nomme pas de vue."""
        Line = self.env["wms.reception.control.line"]
        plain = self.env.ref(
            "wms_reception_control.wms_reception_control_line_list_default"
        )
        scan_list = self.env.ref(
            "wms_reception_control.wms_reception_control_line_list"
        )
        self.assertEqual(Line.get_view(view_type="list")["id"], plain.id)
        arch = etree.fromstring(Line.get_view(plain.id, "list")["arch"])
        self.assertEqual(
            [node.get("name") for node in arch.xpath("/list/field")],
            [
                "control_id",
                "pallet_id",
                "product_id",
                "lot_id",
                "carton_qty",
                "line_status",
            ],
        )
        self.assertLess(plain.priority, scan_list.priority)

    def test_scan_on_a_validated_sheet_is_refused(self):
        """Une fiche validée ne se modifie plus : le serveur refuse le scan,
        quel que soit l'appelant, en nommant la fiche (tâche 525)."""
        user = new_test_user(
            self.env, login="scan525", groups="stock.group_stock_user"
        )
        control = self._make_control()
        line = self._add_line(control)
        control.with_context(**{SERVER_GUARD_CONTEXT_KEY: SERVER_GUARD}).write(
            {"state": "validated"}
        )
        self.assertEqual(control.state, "validated")
        for code in (line.pallet_id.barcode, "NO-SUCH-525", ""):
            with self.subTest(code=code), self.assertRaises(UserError) as caught:
                self._scan(control.with_user(user), code)
            self.assertIn(
                "Reception control %s is validated" % control.name,
                str(caught.exception),
            )

    def test_scan_of_a_pallet_of_another_sheet_names_that_sheet(self):
        with self.assertRaises(UserError) as caught:
            self._scan(self.control, self.other_line.pallet_id.barcode)
        message = str(caught.exception)
        self.assertIn(self.other_control.name, message)
        self.assertIn(self.other_line.pallet_id.name, message)

    def test_scan_of_an_unknown_code_is_refused(self):
        with self.assertRaises(UserError) as caught:
            self._scan(self.control, "NO-SUCH-PALLET-523")
        self.assertIn(
            "No pallet carries the barcode NO-SUCH-PALLET-523", str(caught.exception)
        )

    def test_scan_of_a_pallet_on_no_sheet_is_refused(self):
        pallet = self._make_pallet()
        with self.assertRaises(UserError) as caught:
            self._scan(self.control, pallet.barcode)
        self.assertIn(pallet.name, str(caught.exception))

    def test_empty_scan_is_refused(self):
        for code in (False, "", "   ", 42):
            with self.subTest(code=code), self.assertRaises(UserError) as caught:
                self._scan(self.control, code)
            self.assertIn("Scan a pallet label first.", str(caught.exception))

    def test_a_stock_user_scans_without_writing_the_sheet(self):
        """Un simple utilisateur stock scanne : la fiche n'est pas écrite."""
        user = new_test_user(
            self.env, login="scan523", groups="stock.group_stock_user"
        )
        control = self.control.with_user(user)
        self.env.flush_all()
        before = (control.write_date, control.state)
        action = self._scan(control, self.line.pallet_id.barcode)
        self.env.flush_all()
        self.assertEqual((control.write_date, control.state), before)
        self.assertEqual(action["res_id"], self.line.id)
        with self.assertRaises(UserError):
            self._scan(control, self.other_line.pallet_id.barcode)


OPEN_SCANNED_PALLET = """
(async () => {
    const env = odoo.__WOWL_DEBUG__.root.env;
    const waitFor = async (selector, text) => {
        const deadline = Date.now() + 20000;
        while (Date.now() < deadline) {
            const found = [...document.querySelectorAll(selector)].find(
                (element) => element.innerText.includes(text)
            );
            if (found) {
                return found;
            }
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
        throw new Error("nothing matches " + selector + " " + text);
    };
    // Un lecteur clavier : des frappes rapides puis Entrée, hors de tout champ
    // (le contrôleur n'est pas en train de saisir).
    const scan = (code) => {
        if (document.activeElement && document.activeElement !== document.body) {
            document.activeElement.blur();
        }
        const target = document.body;
        for (const key of code + "\\n") {
            target.dispatchEvent(new KeyboardEvent("keydown", {
                key: key === "\\n" ? "Enter" : key, bubbles: true,
            }));
        }
    };
    // Une fiche jamais enregistrée : le scan est ignoré, et le dit.
    await env.services.action.doAction({
        type: "ir.actions.act_window",
        res_model: "wms.reception.control",
        views: [[%(view_id)s, "form"]],
    });
    await waitFor(".o_form_view .o_wms_reception_pallet_scan", "");
    scan(%(saved_barcode)s);
    await waitFor(".o_notification", "Save the sheet before scanning a pallet.");
    if (document.querySelector(".modal")) {
        throw new Error("a scan on an unsaved sheet opened a dialog");
    }
    await env.services.action.doAction({
        type: "ir.actions.act_window",
        res_model: "wms.reception.control",
        res_id: %(control_id)s,
        views: [[%(view_id)s, "form"]],
    }, { clearBreadcrumbs: true });
    await waitFor(".o_breadcrumb", %(control)s);
    await waitFor(".o_form_view .o_wms_reception_pallet_scan", "");
    if (document.querySelector("button[name='action_open_scanned_pallet']")) {
        throw new Error("the sheet still has a button to tap");
    }
    scan("NO-SUCH-523");
    const dialog = await waitFor(".modal", "NO-SUCH-523");
    const modalGone = async () => {
        while (document.querySelector(".modal")) {
            await new Promise((resolve) => setTimeout(resolve, 100));
        }
    };
    dialog.querySelector(".modal-footer button").click();
    await modalGone();
    // Une palette ajoutée à l'écran, fiche non enregistrée : le scan
    // enregistre la fiche avant d'interroger le serveur.
    const add = await waitFor("[name='line_ids'] button", "Add");
    add.click();
    await waitFor(".modal .o_form_view [name='pallet_id']", "");
    // Boîte de la ligne ouverte : un scan, même d'une palette de la fiche,
    // n'emmène nulle part et ne perd pas la saisie.
    scan(%(saved_barcode)s);
    await waitFor(
        ".o_notification", "Close the open dialog before scanning a pallet."
    );
    await new Promise((resolve) => setTimeout(resolve, 500));
    if (!document.querySelector(".modal .o_form_view [name='pallet_id']")) {
        throw new Error("a scan under the line dialog closed the dialog");
    }
    // La boîte montre elle-même un formulaire de ligne : seule la page
    // derrière elle compte.
    if ([...document.querySelectorAll("button[name='action_suggest_location']")]
            .some((button) => !button.closest(".modal"))) {
        throw new Error("a scan under the line dialog opened a line behind it");
    }
    const palletInput = document.querySelector(
        ".modal .o_form_view [name='pallet_id'] input"
    );
    // Sur un téléphone, le champ palette est en lecture seule : le toucher
    // ouvre la recherche des palettes, où l'on touche la sienne.
    palletInput.click();
    (await waitFor(
        ".modal .o_kanban_record, .modal .o_data_row", %(pallet)s
    )).click();
    const deadline = Date.now() + 20000;
    while (!document.querySelector(".modal [name='product_id'] input")?.value) {
        if (Date.now() > deadline) {
            throw new Error("the pallet did not fill the article");
        }
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    document.querySelector(".modal .modal-footer .btn-primary").click();
    await modalGone();
    await waitFor("[name='line_ids'] .o_kanban_record", %(pallet)s);
    if (!document.querySelector(".o_form_status_indicator_buttons:not(.invisible)")) {
        throw new Error("the sheet should hold an unsaved pallet line");
    }
    // Un double scan : le second arrive pendant le traitement du premier
    // (enregistrement de la fiche, puis appel au serveur) ; il est ignoré,
    // et le dit, et le premier ouvre la ligne.
    scan(%(barcode)s);
    scan(%(barcode)s);
    await waitFor(".o_notification", "The previous scan is still being processed.");
    // La ligne s'ouvre en pleine page, avec son bouton « Suggérer ».
    await waitFor(".o_form_view button[name='action_suggest_location']", "");
    const pallet = document.querySelector(".o_form_view [name='pallet_id'] input");
    if (!pallet || pallet.value !== %(pallet)s) {
        throw new Error("the scan opened another line: " + (pallet && pallet.value));
    }
    console.log("test successful");
})().catch((error) => console.error(error.message));
"""


@tagged("post_install", "-at_install")
class TestPalletScanOnPhone(PalletScanFixture, HttpCase):
    browser_size = "412x915"
    touch_enabled = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_fixture()
        # Sur une base neuve, OdooBot ouvre sa conversation au premier
        # chargement et couvre l'écran du téléphone.
        admin = cls.env.ref("base.user_admin")
        if "odoobot_state" in admin._fields:
            admin.odoobot_state = "disabled"

    def test_scanning_a_label_opens_the_pallet_line_on_a_phone(self):
        """Un scan seul ouvre la ligne, sans rien toucher ; un code refusé
        affiche son refus et ne reste nulle part ; une palette ajoutée à
        l'écran, fiche non enregistrée, ouvre sa ligne au scan suivant ;
        un scan sous la boîte de saisie d'une ligne est ignoré. Un scan
        ignoré le dit (tâche 525) : fiche jamais enregistrée, boîte de
        dialogue ouverte, scan précédent encore en cours."""
        pallet = self._make_pallet()  # sur aucune fiche : ajoutée à l'écran
        self.browser_js(
            "/odoo",
            OPEN_SCANNED_PALLET
            % {
                "control_id": self.control.id,
                "view_id": self.env.ref(
                    "wms_reception_control.wms_reception_control_mobile_form"
                ).id,
                "control": json.dumps(self.control.name),
                "barcode": json.dumps(pallet.barcode),
                "saved_barcode": json.dumps(self.line.pallet_id.barcode),
                "pallet": json.dumps(pallet.display_name),
            },
            ready="odoo.isReady",
            login="admin",
        )
