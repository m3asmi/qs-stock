# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le niveau scanné et la proposition prise valent le scan de la destination.

Au rangement armé de ``wms_scan_enforce``, la validation exige la palette et
l'emplacement scannés. Un libellé de niveau scanné, la position choisie à
nouveau à la confirmation, ou la proposition prise laissaient la ligne sans
preuve, et la validation refusait. La preuve est désormais la position
réellement retenue.

Aucun des deux modules ne dépend de l'autre : ce module appelle le crochet de
``wms_scan_enforce`` quand il est installé. Les premiers tests prouvent ces
appels, quel que soit l'ordre de chargement ; les suivants, le rangement de
bout en bout, quand ``wms_scan_enforce`` est installé.
"""

from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests.common import TransactionCase, tagged

_HOOK = "_wms_note_scanned_destination"


@tagged("post_install", "-at_install")
class TestPutawayProof(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Location = cls.env["stock.location"]
        cls.stock = cls.env.ref("stock.stock_location_stock")
        chamber = Location.create(
            {
                "name": "Chambre PP",
                "usage": "internal",
                "location_id": cls.stock.id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "PP",
                "wms_chamber_type": "storage",
                "wms_wall_position": 4,
            }
        )
        storage_category = cls.env["stock.storage.category"].create(
            {"name": "Putaway proof", "allow_new_product": "mixed"}
        )
        cls.env["wms.location.generator"].create(
            {
                "chamber_id": chamber.id,
                "rack_start": 1,
                "rack_count": 1,
                "level_count": 1,
                "depth_to": 3,
                "storage_category_id": storage_category.id,
            }
        )._wms_generate()
        cls.p01, cls.p02, cls.p03 = Location._wms_level_bins("PP-R01-E1").sorted(
            "wms_depth_position"
        )
        cls.shelf = Location.create(
            {"name": "Quai PP", "usage": "internal", "location_id": cls.stock.id}
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client preuve"})
        category = cls.env["wms.zone.category"].create(
            {"name": "Preuve catégorie", "code": "PUTAWAY_PROOF_CAT"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article preuve",
                "is_storable": True,
                "wms_zone_category_id": category.id,
            }
        )
        cls.package = cls.env["stock.package"].create({"name": "PAL-PREUVE-1"})
        cls.env["stock.quant"].create(
            {
                "product_id": cls.product.id,
                "location_id": cls.shelf.id,
                "quantity": 50,
                "package_id": cls.package.id,
                "owner_id": cls.owner.id,
            }
        )
        cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": category.id,
                "carton_qty": 50,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": cls.package.id,
            }
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Cariste preuve",
                "login": "cariste.preuve",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        cls.option_group = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        )
        type_vals = {
            "name": "Rangement preuve",
            "code": "internal",
            "sequence_code": "PPR",
            "warehouse_id": cls.stock.warehouse_id.id,
            "default_location_src_id": cls.shelf.id,
            "default_location_dest_id": cls.stock.id,
            "barcode_option_group_id": cls.option_group.id,
        }
        cls.armed = "wms_scan_required" in cls.env["stock.picking.type"]._fields
        if cls.armed:
            type_vals["wms_scan_required"] = True
        cls.putaway_type = cls.env["stock.picking.type"].create(type_vals)
        cls.engine_class = type(cls.env["wms.location.engine"])

    # ------------------------------------------------------------------
    # Les appels du crochet, quel que soit l'ordre de chargement
    # ------------------------------------------------------------------
    def _level_wizard(self, **vals):
        wizard = self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_type_code": "internal",
                "package_id": self.package.id,
                "owner_id": self.owner.id,
                "barcode": "PP-R01-E1",
                **vals,
            }
        )
        return wizard

    def _patched_hook(self):
        return patch.object(
            type(self.env["wiz.stock.barcodes.read.picking"]), _HOOK, create=True
        )

    def test_a_scanned_level_calls_the_hook(self):
        with self._patched_hook() as hook:
            wizard = self._level_wizard()
            self.assertTrue(wizard.process_barcode_location_dest_id())
        self.assertEqual(wizard.location_dest_id, self.p03)
        hook.assert_called_once_with(replaced=False)

    def test_a_level_read_in_manual_entry_does_not_call_the_hook(self):
        with self._patched_hook() as hook:
            wizard = self._level_wizard(manual_entry=True)
            self.assertTrue(wizard.process_barcode_location_dest_id())
        hook.assert_not_called()

    def test_a_position_chosen_again_calls_the_hook_with_the_old_one(self):
        wizard = self._level_wizard()
        wizard.process_barcode_location_dest_id()
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        with self._patched_hook() as hook:
            self.assertFalse(wizard._wms_confirm_level())
        self.assertEqual(wizard.location_dest_id, self.p02)
        hook.assert_called_once_with(replaced=self.p03)

    def test_the_suggestion_taken_calls_the_hook(self):
        wizard = self._level_wizard(picking_type_code="incoming")
        wizard.process_barcode_location_dest_id()
        with (
            patch.object(self.engine_class, "suggest_locations", return_value=self.p01),
            patch.object(self.engine_class, "explain", return_value="proposée"),
            self._patched_hook() as hook,
        ):
            wizard.action_wms_use_suggestion()
        self.assertEqual(wizard.location_dest_id, self.p01)
        self.assertFalse(wizard.wms_level_label, "une position choisie en clair")
        hook.assert_called_once_with(replaced=False)

    # ------------------------------------------------------------------
    # Le rangement de bout en bout, avec ``wms_scan_enforce``
    # ------------------------------------------------------------------
    def _require_enforce(self):
        if not self.armed:
            self.skipTest("wms_scan_enforce n'est pas installé")

    def _putaway(self):
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.putaway_type.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 50,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.shelf.id,
                            "location_dest_id": self.stock.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(picking.move_line_ids.package_id, self.package)
        return picking

    def _screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _read(self, screen, barcode):
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _confirm(self, picking, screen):
        if picking.move_line_ids.filtered("barcode_scanned"):
            return
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)

    def _assert_proven_and_validated(self, picking, location):
        line = picking.move_line_ids
        self.assertEqual(
            (line.wms_scan_package_id, line.wms_scan_location_dest_id),
            (self.package, location),
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(self.package.location_id, location)

    def test_a_scanned_level_proves_the_putaway(self):
        self._require_enforce()
        picking = self._putaway()
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self._read(screen, "PP-R01-E1")
        self.assertEqual(screen.location_dest_id, self.p03, screen.message)
        self._confirm(picking, screen)
        self._assert_proven_and_validated(picking, self.p03)

    def test_the_position_chosen_again_proves_the_putaway(self):
        self._require_enforce()
        self.option_group.is_manual_confirm = True
        picking = self._putaway()
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self._read(screen, "PP-R01-E1")
        self.assertEqual(screen.location_dest_id, self.p03, screen.message)
        # Entre le scan et la confirmation, un autre cariste a pris P03.
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        screen.product_qty = 50
        self.assertFalse(screen.action_confirm())
        self.assertEqual(screen.location_dest_id, self.p02)
        self.assertIn(self.p02.display_name, screen.message)
        self.assertTrue(screen.action_confirm(), screen.message)
        self._assert_proven_and_validated(picking, self.p02)

    def test_a_level_read_in_manual_entry_proves_nothing(self):
        self._require_enforce()
        picking = self._putaway()
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        screen.manual_entry = True
        self._read(screen, "PP-R01-E1")
        self.assertEqual(screen.location_dest_id, self.p03, screen.message)
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertFalse(picking.move_line_ids.wms_scan_location_dest_id)
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_the_suggestion_taken_proves_the_putaway(self):
        self._require_enforce()
        self.option_group.is_manual_confirm = True
        picking = self._putaway()
        screen = self._screen(picking)
        # The deepest bin of the empty level: the one the level rule takes.
        with (
            patch.object(self.engine_class, "suggest_locations", return_value=self.p03),
            patch.object(self.engine_class, "explain", return_value="proposée"),
        ):
            self._read(screen, self.package.name)
            # Le rangement interne armé montre la proposition.
            self.assertEqual(screen.wms_suggested_location_id, self.p03)
            self.assertEqual(screen.wms_suggestion_reason, "proposée")
            screen.action_wms_use_suggestion()
        self.assertEqual(screen.location_dest_id, self.p03)
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        self._assert_proven_and_validated(picking, self.p03)

    def test_no_suggestion_on_an_unarmed_internal_transfer(self):
        self._require_enforce()
        self.putaway_type.wms_scan_required = False
        picking = self._putaway()
        screen = self._screen(picking)
        with (
            patch.object(
                self.engine_class, "suggest_locations", return_value=self.p01
            ) as suggest,
            patch.object(self.engine_class, "explain", return_value="proposée"),
        ):
            self._read(screen, self.package.name)
            self.assertFalse(screen.wms_suggested_location_id)
            self.assertFalse(screen.wms_suggestion_reason)
        suggest.assert_not_called()
