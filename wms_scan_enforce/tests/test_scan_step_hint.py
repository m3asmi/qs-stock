# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""L'en-tête de l'écran de scan dit, en français, ce qu'il reste à faire.

Recette MKZ du 29 octobre 2026 au téléphone (sortie MKZ/OUT/00005, palette
PAL-00008) : l'en-tête lisait « Scanner Package » avant le scan, puis
« PAL-00008 (Scanner ) » après. L'indication d'OCA joint les noms des options
à scanner à l'étape en cours : ces noms sont des données anglaises, que le
catalogue ne traduit pas, et l'étape de la quantité n'a rien à scanner.
"""

import importlib.util
from pathlib import Path

from odoo.fields import Command
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

#: Le nom français de chaque option des écrans de scan des transferts.
FRENCH_NAMES = {
    "stock_barcodes_option_package_picking_out": ("Package", "Palette"),
    "stock_barcodes_option_product_picking_out": ("Product", "Article"),
    "stock_barcodes_option_location_picking_out": ("Source", "Emplacement"),
    "stock_barcodes_option_product_qty_picking_out": ("Qty.", "Quantité"),
    "stock_barcodes_option_location_dest_picking_in": ("Dest.", "Emplacement"),
    "stock_barcodes_option_product_picking_in": ("Product", "Article"),
    "stock_barcodes_option_product_qty_picking_in": ("Product Qty", "Quantité"),
    "stock_barcodes_option_location_picking_internal": ("Source", "Origine"),
    "stock_barcodes_option_product_picking_internal": ("Prod.", "Article"),
    "stock_barcodes_option_package_picking_internal": ("Package", "Palette"),
    "stock_barcodes_option_location_dest_picking_internal": ("Dest.", "Destination"),
    "stock_barcodes_option_product_qty_picking_internal": ("Qty", "Quantité"),
}

MIGRATION = Path(__file__).parents[1] / "migrations" / "20.0.2.4.0" / "post-migrate.py"


def _option(env, xmlid):
    return env.ref(f"stock_barcodes.{xmlid}")


class TestScanOptionNames(TransactionCase):
    def test_options_carry_french_names(self):
        """Les options des écrans de sortie, d'entrée et de transfert interne
        portent le vocabulaire de l'écran « Réception rangée »."""
        for xmlid, (_english, french) in FRENCH_NAMES.items():
            self.assertEqual(_option(self.env, xmlid).name, french, xmlid)

    def test_lot_keeps_its_name(self):
        for group in ("out", "in", "internal"):
            option = _option(self.env, f"stock_barcodes_option_lot_picking_{group}")
            self.assertEqual(option.name, "Lot")

    def _migrate(self):
        spec = importlib.util.spec_from_file_location("wms_scan_enforce_mig_2_4", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, "20.0.2.3.0")
        self.env.invalidate_all()

    def test_migration_renames_only_english_names(self):
        """Sur une base installée, la migration nomme en français une option
        restée anglaise, et garde le nom qu'un administrateur a changé."""
        package = _option(self.env, "stock_barcodes_option_package_picking_out")
        quantity = _option(self.env, "stock_barcodes_option_product_qty_picking_out")
        package.name = "Package"
        quantity.name = "Cartons"
        self.env.flush_all()
        self._migrate()
        self.assertEqual(package.name, "Palette")
        self.assertEqual(quantity.name, "Cartons")
        # Rejouée, elle ne change plus rien.
        self._migrate()
        self.assertEqual(package.name, "Palette")
        self.assertEqual(quantity.name, "Cartons")


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanStepHint(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier indication",
                "login": "magasinier.indication",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                        ]
                    )
                ],
            }
        )
        cls.product = cls._make_product("Article indication", "PI-375")
        cls.pallet = cls._make_pallet(cls.product, 30, owner=cls.alpha, name="PI375")
        cls.pallet.package_id.quant_ids.owner_id = cls.alpha

    def _screen(self, demand):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": self.alpha.id,
                "owner_id": self.alpha.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": demand,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def test_hint_names_the_pallet_then_the_quantity(self):
        """Avant le scan : la palette à scanner ; après : la quantité à saisir,
        et plus jamais « Scanner » suivi de rien. La sortie n'entame la
        palette de 30 que pour 20 : l'écran ne propose rien, la quantité se
        tape."""
        screen = self._screen(20)
        self.assertEqual(screen.message, "Scan Palette")
        screen._barcode_scanned = self.pallet.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, self.pallet.package_id, screen.message)
        # Ce que le formulaire fait quand l'étape change après le scan.
        screen.action_show_step()
        self.assertEqual(screen.step, 3)
        self.assertEqual(screen.message_type, "info_page")
        # OCA précède le message du code lu : « PAL-00008 (Saisir Quantité) ».
        self.assertEqual(
            screen.message, f"{self.pallet.package_id.name} (Enter Quantité)"
        )

    def test_hint_after_a_whole_pallet_counts_it(self):
        """La palette prise entière : son scan la compte (décision de Rachid du
        2 novembre 2026) ; l'en-tête ne demande ni de vérifier ni de saisir sa
        quantité, l'écran revient à la palette suivante."""
        screen = self._screen(30)
        package = self.pallet.package_id
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        counted = screen.picking_id.move_line_ids.filtered(
            lambda line: line.package_id == package and line.barcode_scanned
        )
        self.assertEqual(sum(counted.mapped("quantity")), 30, screen.message)
        self.assertFalse(screen.package_id)
        self.assertFalse(screen.product_qty)
        self.assertNotIn("Review and confirm", screen.message or "")
        self.assertNotIn("Quantité", screen.message or "")
