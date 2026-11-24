# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'écran de scan des transferts tient sur un téléphone (412 px).

Recette de terrain du 29 octobre 2026 : le magasinier de MKZ scanne une
sortie sur un Pixel 7. La palette est lue, mais l'écran est jugé « pas
correct » : un cadre photo vide prend la place de la photo absente, une barre
orange pleine largeur sous chaque champ ne fait que vider ce champ, les
cartons comptés s'affichent « 0,00 / 10,00 », et deux coches identiques
ferment la barre du bas sans dire laquelle valide le transfert.

Le correctif ne touche que l'affichage, par des vues héritées : ces tests
lisent l'écran tel que l'assemble l'héritage, sans dépendre des groupes de
l'utilisateur de test.
"""
import ast

from lxml import etree

from odoo.tests.common import TransactionCase
from odoo.tools.safe_eval import safe_eval

PICKING_SCAN_VIEW = "stock_barcodes.view_stock_barcodes_read_picking_form"
TODO_CARD_VIEW = "stock_barcodes.view_stock_barcodes_todo_kanban"

#: Les boutons de la barre du bas de l'écran de scan des transferts.
BAR_BUTTONS = {
    "action_show_detailed_operations",
    "action_add_scan_manual",
    "action_put_in_pack",
    "action_validate_picking",
    "action_clean_values",
    "action_confirm",
    "action_force_done",
}


def has_class(name):
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


class TestScanScreenCompact(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.arch = etree.fromstring(cls.env.ref(PICKING_SCAN_VIEW).get_combined_arch())
        cls.todo_arch = etree.fromstring(cls.env.ref(TODO_CARD_VIEW).get_combined_arch())

    def _one(self, arch, xpath):
        nodes = arch.xpath(xpath)
        self.assertEqual(len(nodes), 1, f"{xpath} doit désigner un seul élément")
        return nodes[0]

    def _classes(self, node):
        return set((node.get("class") or "").split())

    def _options(self, node):
        return ast.literal_eval(node.get("options") or "{}")

    def test_photo_or_native_placeholder_only_after_product_selection(self):
        """Le widget image montre la photo ou son repère natif, jamais à vide."""
        photo = self._one(self.arch, "//field[@name='wms_product_image']")
        self.assertEqual(photo.get("widget"), "image")
        invisible = photo.get("invisible")
        self.assertTrue(
            safe_eval(invisible, {"product_id": False, "wms_product_image": False}),
            "Avant le scan d'un article, aucun repère photo ne doit occuper l'écran",
        )
        self.assertFalse(
            safe_eval(invisible, {"product_id": 1, "wms_product_image": False}),
            "Sans image, le widget doit afficher le repère natif d'Odoo",
        )
        self.assertFalse(
            safe_eval(invisible, {"product_id": 1, "wms_product_image": "1.2 Kb"}),
            "La photo d'un article qui en a une reste affichée au scan",
        )

    def test_clear_buttons_are_small_trash_icons(self):
        """Vider un champ : une petite corbeille, plus une barre orange."""
        for name in ("action_clean_package", "action_clean_product", "action_clean_lot"):
            button = self._one(self.arch, f"//button[@name='{name}']")
            classes = self._classes(button)
            self.assertNotIn("btn-warning", classes, name)
            self.assertIn("wms_scan_clear", classes, name)
            self.assertEqual(button.get("icon"), "delete", name)
        for name, field in (
            ("action_clean_product", "product_id"),
            ("action_clean_lot", "lot_id"),
        ):
            row = self._one(self.arch, f"//button[@name='{name}']").getparent()
            self.assertIn(
                "wms_scan_field_row",
                self._classes(row),
                f"La corbeille de {field} doit tenir sur la ligne du champ",
            )
            self.assertTrue(row.xpath(f"./field[@name='{field}']"), name)

    def test_todo_card_reset_is_a_small_trash(self):
        """La corbeille de la carte « à faire » : même action, plus un carré jaune."""
        button = self._one(self.todo_arch, "//button[@name='action_reset_lines']")
        classes = self._classes(button)
        self.assertNotIn("btn-warning", classes)
        self.assertLessEqual({"btn-link", "text-danger", "mx-auto", "d-block"}, classes)
        self.assertEqual(button.get("type"), "object")
        self.assertEqual(button.get("icon"), "delete")
        self.assertEqual(button.get("context"), "{'wiz_barcode_id': parent.id}")
        self.assertEqual(button.get("data-hotkey"), "2")

    def test_quantities_hide_trailing_zeros(self):
        """« 0,00 / 10,00 » devient « 0 / 10 » ; une fraction garde ses décimales."""
        for xpath in (
            "//field[@name='total_product_qty_done']",
            "//field[@name='total_product_uom_qty']",
            "//group[@name='option_qty']//field[@name='product_qty']",
            "//group[@name='option_qty_info']//field[@name='product_qty']",
            "//field[@name='move_line_ids']//templates//field[@name='qty_picked']",
        ):
            options = self._options(self._one(self.arch, xpath))
            self.assertTrue(options.get("hide_trailing_zeros"), xpath)
            self.assertNotIn("digits", options, f"{xpath} : la précision ne change pas")
        stepper = self._one(self.arch, "//group[@name='option_qty']//field[@name='product_qty']")
        self.assertTrue(self._options(stepper).get("auto_select"))
        for name in ("qty_done", "product_uom_qty", "package_product_qty"):
            self.assertFalse(
                self.todo_arch.xpath(f"//templates//*[@t-out='record.{name}.value']"),
                f"La carte à faire ne doit plus imprimer {name} à deux décimales",
            )
            card_field = self._one(self.todo_arch, f"//templates//field[@name='{name}']")
            self.assertTrue(self._options(card_field).get("hide_trailing_zeros"), name)

    def test_quantity_formatting_with_previous_barcode_parent(self):
        """The earlier barcode card still assembles during a module upgrade."""
        view = self.env.ref(PICKING_SCAN_VIEW)
        parent = etree.fromstring(view.arch_db.encode())
        fields = parent.xpath("//field[@name='move_line_ids']//field[@name='qty_picked']")
        self.assertEqual(len(fields), 2)
        for field in fields:
            field.set("name", "quantity")
        view.write({"arch_db": etree.tostring(parent, encoding="unicode")})

        arch = etree.fromstring(view.get_combined_arch())
        card_qty = self._one(
            arch, "//field[@name='move_line_ids']//templates//field[@name='quantity']"
        )
        self.assertTrue(self._options(card_qty).get("hide_trailing_zeros"))

    def test_bottom_bar_buttons_carry_a_short_label(self):
        """Chaque bouton du bas dit ce qu'il fait ; les deux coches diffèrent."""
        bar = self._one(self.arch, f"//div[{has_class('oe_stock_barcodes_bottombar')}]")
        labels = {}
        for button in bar.xpath(".//button[@name]"):
            name = button.get("name")
            if name not in BAR_BUTTONS:
                continue
            self.assertIn("flex-column", self._classes(button), f"{name} : libellé sous l'icône")
            spans = button.xpath("./span")
            self.assertEqual(len(spans), 1, f"{name} : un seul libellé")
            span = spans[0]
            self.assertIn("wms_scan_bar_label", self._classes(span), name)
            self.assertNotIn(
                "d-none", self._classes(span), f"{name} : libellé visible au téléphone"
            )
            text = (span.text or "").strip()
            self.assertTrue(0 < len(text) <= 10, f"{name} : libellé court, pas {text!r}")
            labels.setdefault(name, set()).add(text)
        self.assertEqual(set(labels), BAR_BUTTONS)
        self.assertNotEqual(
            labels["action_validate_picking"],
            labels["action_confirm"],
            "La validation du transfert et la confirmation de la ligne doivent se distinguer",
        )

    def test_bottom_bar_labels_read_in_french(self):
        """Le téléphone de l'opérateur est en français : les libellés aussi.

        Odoo 20 prend un `<span class="…">` posé seul comme un terme entier,
        balise comprise : une entrée du catalogue réduite au texte ne le
        traduirait jamais.
        """
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["wms_scan_enforce"], ["fr_FR"])
        view = self.env.ref(PICKING_SCAN_VIEW).with_context(lang="fr_FR")
        arch = etree.fromstring(view.get_combined_arch())
        bar = self._one(arch, f"//div[{has_class('oe_stock_barcodes_bottombar')}]")
        labels = {
            button.get("name"): button.xpath("string(./span)").strip()
            for button in bar.xpath(".//button[@name]")
            if button.get("name") in BAR_BUTTONS
        }
        self.assertEqual(labels["action_validate_picking"], "Valider")
        self.assertEqual(labels["action_confirm"], "Enregistrer")
        self.assertEqual(labels["action_show_detailed_operations"], "Détails")

    def test_restore_to_pending_reads_in_french(self):
        """Rejeu MKZ du 29 octobre 2026 : « Remettre à en attente », mal formé,
        vient du catalogue d'OCA, que celui de ce module ne peut pas écraser.
        Le bouton remplacé à l'identique lit la traduction de ce module."""
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["stock_barcodes", "wms_scan_enforce"], ["fr_FR"]
        )
        view = self.env.ref(TODO_CARD_VIEW).with_context(lang="fr_FR")
        arch = etree.fromstring(view.get_combined_arch())
        button = self._one(
            arch,
            "//button[@name='action_todo_next']"
            "[@confirm and contains(@context, 'pending')]",
        )
        self.assertEqual(button.text.strip(), "Remettre en attente")
        self.assertEqual(
            button.get("confirm"),
            "Ce mouvement sera remis en attente. Êtes-vous sûr ?",
        )
        # Le reste du bouton est celui d'OCA.
        self.assertEqual(button.get("type"), "object")
        self.assertEqual(button.get("data-hotkey"), "3")
        self.assertEqual(
            button.get("invisible"),
            "((is_extra_line == False) and (is_stock_move_line_origin == True))"
            " or qty_done == 0",
        )
        self.assertEqual(
            self._classes(button), {"btn", "btn-warning", "float-end", "btn-sm"}
        )
