# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Les options de scan en français dans tous les groupes de ``stock_barcodes``.

La migration 20.0.2.4.0 n'a nommé en français que les options des écrans de
sortie, d'entrée et de transfert interne. L'inventaire, l'écran d'un bon dont
le type n'a pas de groupe (« Operation options ») et le groupe « Picking
relocation options » disaient encore « Scanner Location » ou « Product est
requis » (recette MKZ du 29 octobre 2026).
"""

import importlib.util
from pathlib import Path

from odoo.tests.common import TransactionCase

#: Option de stock_barcodes : (nom anglais d'OCA, nom français).
FRENCH_NAMES = {
    "stock_barcodes_option_location_picking_relocation": ("Source", "Origine"),
    "stock_barcodes_option_product_picking_relocation": ("Product", "Article"),
    "stock_barcodes_option_package_picking_relocation": ("Package", "Palette"),
    "stock_barcodes_option_result_package_picking_relocation": (
        "Package Dest.",
        "Palette de destination",
    ),
    "stock_barcodes_option_location_dest_picking_relocation": ("Dest.", "Destination"),
    "stock_barcodes_option_product_qty_picking_relocation": ("Product Qty", "Quantité"),
    "stock_barcodes_option_location_id_inventory": ("Location", "Emplacement"),
    "stock_barcodes_option_product_id_inventory": ("Product", "Article"),
    "stock_barcodes_option_product_qty_inventory": ("Product Qty", "Quantité"),
    "stock_barcodes_option_location_id_operation": ("Location", "Emplacement"),
    "stock_barcodes_option_product_id_operation": ("Product", "Article"),
    "stock_barcodes_option_product_qty_operation": ("Product Qty", "Quantité"),
}

#: Les noms anglais que stock_barcodes donne à ses options.
OCA_ENGLISH_NAMES = {
    "Package",
    "Product",
    "Prod.",
    "Source",
    "Dest.",
    "Qty.",
    "Qty",
    "Product Qty",
    "Location",
    "Package Dest.",
}

MIGRATION = Path(__file__).parents[1] / "migrations" / "20.0.2.5.0" / "post-migrate.py"


def _option(env, xmlid):
    return env.ref(f"stock_barcodes.{xmlid}")


class TestScanOptionNamesAllGroups(TransactionCase):
    def test_options_of_every_group_carry_french_names(self):
        """Inventaire, opération et relocation, comme les transferts."""
        for xmlid, (_english, french) in FRENCH_NAMES.items():
            self.assertEqual(_option(self.env, xmlid).name, french, xmlid)

    def test_no_stock_barcodes_option_keeps_an_english_name(self):
        """Toutes les options de stock_barcodes, y compris celles qu'OCA
        ajouterait plus tard à un groupe."""
        option_ids = (
            self.env["ir.model.data"]
            .search(
                [
                    ("module", "=", "stock_barcodes"),
                    ("model", "=", "stock.barcodes.option"),
                ]
            )
            .mapped("res_id")
        )
        options = self.env["stock.barcodes.option"].browse(option_ids)
        # Six groupes, trente options chez OCA : la recherche n'est pas vide.
        self.assertGreaterEqual(len(options), 30)
        english = options.filtered(lambda option: option.name in OCA_ENGLISH_NAMES)
        self.assertFalse(
            english,
            [(option.option_group_id.name, option.name) for option in english],
        )

    def test_lot_keeps_its_name(self):
        for xmlid in (
            "stock_barcodes_option_lot_picking_relocation",
            "stock_barcodes_option_lot_id_inventory",
            "stock_barcodes_option_lot_id_operation",
        ):
            self.assertEqual(_option(self.env, xmlid).name, "Lot", xmlid)

    def test_only_the_name_changes(self):
        """Le champ lu, l'étape et le caractère requis restent ceux d'OCA."""
        result_package = _option(
            self.env, "stock_barcodes_option_result_package_picking_relocation"
        )
        self.assertEqual(result_package.field_name, "result_package_id")
        quantity = _option(self.env, "stock_barcodes_option_product_qty_inventory")
        self.assertEqual(quantity.field_name, "product_qty")
        location = _option(self.env, "stock_barcodes_option_location_id_operation")
        self.assertEqual(location.field_name, "location_id")

    def _migrate(self, version="20.0.2.4.0"):
        spec = importlib.util.spec_from_file_location("wms_scan_enforce_mig_2_5", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, version)
        self.env.invalidate_all()

    def test_migration_renames_only_english_names(self):
        """Sur une base installée, la migration nomme en français une option
        restée anglaise, et garde le nom qu'un administrateur a changé."""
        package = _option(self.env, "stock_barcodes_option_package_picking_relocation")
        quantity = _option(self.env, "stock_barcodes_option_product_qty_inventory")
        location = _option(self.env, "stock_barcodes_option_location_id_operation")
        package.name = "Package"
        quantity.name = "Cartons"
        location.name = "Location"
        self.env.flush_all()
        self._migrate()
        self.assertEqual(package.name, "Palette")
        self.assertEqual(quantity.name, "Cartons")
        self.assertEqual(location.name, "Emplacement")
        # Rejouée, elle ne change plus rien.
        self._migrate()
        self.assertEqual(package.name, "Palette")
        self.assertEqual(quantity.name, "Cartons")
        self.assertEqual(location.name, "Emplacement")

    def test_migration_does_nothing_on_a_new_installation(self):
        package = _option(self.env, "stock_barcodes_option_package_picking_relocation")
        package.name = "Package"
        self.env.flush_all()
        self._migrate(version=None)
        self.assertEqual(package.name, "Package")
