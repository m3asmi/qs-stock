# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le libellé de niveau scanné comme destination (décision du 15 octobre 2026).

L'opérateur scanne le libellé du niveau (``C1-R11-E4``) ; l'écran de scan
reçoit la position choisie par ``wms_warehouse_plan``. Un code qui désigne un
emplacement garde le comportement d'origine. Le choix lui-même est prouvé dans
``wms_warehouse_plan`` ; ici, le branchement.
"""

from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestLevelScan(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Location = cls.env["stock.location"]
        chamber = Location.create(
            {
                "name": "Chambre LS",
                "usage": "internal",
                "location_id": cls.env.ref("stock.stock_location_stock").id,
                "is_zone": True,
                "wms_is_chamber": True,
                "wms_chamber_code": "LS",
                "wms_chamber_type": "storage",
                "wms_wall_position": 3,
            }
        )
        storage_category = cls.env["stock.storage.category"].create(
            {"name": "Level scan", "allow_new_product": "mixed"}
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
        cls.p01, cls.p02, cls.p03 = Location._wms_level_bins("LS-R01-E1").sorted(
            "wms_depth_position"
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client niveau"})
        # Une catégorie sanitaire : une couche client (ONSSA) l'exige sur tout
        # article stockable.
        category = cls.env["wms.zone.category"].create(
            {"name": "Niveau catégorie", "code": "LEVEL_SCAN_CAT"}
        )
        cls.product, cls.other_product = cls.env["product.product"].create(
            [
                {
                    "name": name,
                    "is_storable": True,
                    "wms_zone_category_id": category.id,
                }
                for name in ("Article niveau", "Autre article niveau")
            ]
        )
        cls.package = cls.env["stock.package"].create({"name": "PAL-NIVEAU-1"})
        cls.env["wms.pallet"].create(
            {
                "owner_id": cls.owner.id,
                "product_id": cls.product.id,
                "sanitary_category_id": category.id,
                "carton_qty": 10,
                "dimension_id": cls.env.ref("wms_pallet.pallet_dimension_euro").id,
                "package_id": cls.package.id,
            }
        )

    def _scan(self, barcode, **vals):
        wizard = self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_type_code": "incoming",
                "result_package_id": self.package.id,
                "barcode": barcode,
                **vals,
            }
        )
        return wizard, wizard.process_barcode_location_dest_id()

    def test_level_label_sets_the_deepest_free_position(self):
        wizard, found = self._scan("LS-R01-E1")
        self.assertTrue(found)
        self.assertEqual(wizard.location_dest_id, self.p03)

    def test_level_label_uses_the_pallet_goods(self):
        # La palette scannée porte l'article, l'écran le client : le niveau qui
        # contient déjà cet article les accepte, la position suivante est prise.
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
        self.assertTrue(found)
        self.assertEqual(wizard.location_dest_id, self.p02)
        self.assertEqual(wizard.wms_level_label, "LS-R01-E1")

    def test_level_checks_the_owner_written_on_the_line(self):
        # La ligne prend le client de l'écran ou du transfert, jamais celui de
        # la palette : c'est lui que le niveau contrôle.
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        other_owner = self.env["res.partner"].create({"name": "Autre client"})
        wizard, found = self._scan("LS-R01-E1", owner_id=other_owner.id)
        self.assertFalse(found)
        self.assertFalse(wizard.location_dest_id)
        self.assertIn(self.owner.display_name, wizard.message)

    def _assert_stops_on_the_new_position(self, wizard):
        """P03 prise entre-temps : la confirmation s'arrête et montre P02 ;
        la suivante passe sur P02."""
        self.assertFalse(wizard._wms_confirm_level())
        self.assertEqual(wizard.location_dest_id, self.p02)
        self.assertEqual(wizard.message_type, "more_match")
        self.assertIn(self.p02.display_name, wizard.message)
        self.assertTrue(wizard._wms_confirm_level())
        self.assertEqual(wizard.location_dest_id, self.p02)

    def test_confirmation_chooses_the_position_again(self):
        # Entre le scan et la confirmation, un autre opérateur a pris P03.
        wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
        self.assertEqual(wizard.location_dest_id, self.p03)
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        self._assert_stops_on_the_new_position(wizard)

    def test_a_missed_scan_keeps_the_level_choice(self):
        wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
        wizard.barcode = "LS-R09-E1"
        self.assertFalse(wizard.process_barcode_location_dest_id())
        self.assertEqual(wizard.location_dest_id, self.p03)
        self.assertEqual(wizard.wms_level_label, "LS-R01-E1")
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        self._assert_stops_on_the_new_position(wizard)

    def test_internal_transfer_confirmation_chooses_again(self):
        wizard, found = self._scan(
            "LS-R01-E1", owner_id=self.owner.id, picking_type_code="internal"
        )
        self.assertEqual(wizard.location_dest_id, self.p03)
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        self._assert_stops_on_the_new_position(wizard)

    def test_confirmation_keeps_a_destination_changed_by_hand(self):
        wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
        stock = self.env.ref("stock.stock_location_stock")
        wizard.location_dest_id = stock
        self.assertTrue(wizard._wms_confirm_level())
        self.assertEqual(wizard.location_dest_id, stock)

    def test_confirmation_refuses_a_level_filled_meanwhile(self):
        wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p01, 1.0, owner_id=self.owner
        )
        self.assertFalse(wizard._wms_confirm_level())
        self.assertEqual(wizard.message_type, "more_match")
        self.assertIn("LS-R01-E1", wizard.message)

    def test_refusal_is_shown_as_a_scan_error(self):
        self.env["stock.quant"]._update_available_quantity(
            self.other_product, self.p03, 1.0, owner_id=self.owner
        )
        wizard, found = self._scan("LS-R01-E1")
        self.assertFalse(found)
        self.assertFalse(wizard.location_dest_id)
        self.assertEqual(wizard.message_type, "more_match")
        self.assertIn("LS-R01-E1", wizard.message)
        self.assertIn(self.other_product.display_name, wizard.message)

    def test_a_position_barcode_is_unchanged(self):
        # Le nom complet de la position, imprimé en code-barres : la position
        # scannée est prise telle quelle, même si le niveau en choisirait une
        # autre (P03).
        self.p01.barcode = self.p01.name
        wizard, found = self._scan("LS-R01-E1-P01")
        self.assertTrue(found)
        self.assertEqual(wizard.location_dest_id, self.p01)

    def test_a_location_barcode_wins_over_a_level_label(self):
        self.p02.barcode = "LS-R01-E1"
        wizard, found = self._scan("LS-R01-E1")
        self.assertTrue(found)
        self.assertEqual(wizard.location_dest_id, self.p02)

    # ------------------------------------------------------------------
    # The position retained by the control sheet (replay of 28 October 2026)
    # ------------------------------------------------------------------

    def _retaining(self, location):
        wizard_class = type(self.env["wiz.stock.barcodes.read.picking"])
        return patch.object(
            wizard_class,
            "_wms_retained_destination",
            lambda wizard, pallet: (location, "retenue"),
        )

    def test_the_level_of_the_retained_position_gives_that_position(self):
        # The level alone would give P03; the control sheet retains P02.
        with self._retaining(self.p02):
            wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
            self.assertTrue(found, wizard.message)
            self.assertEqual(wizard.location_dest_id, self.p02)
            self.assertTrue(wizard._wms_confirm_level(), wizard.message)
            self.assertEqual(wizard.location_dest_id, self.p02)

    def test_a_retained_position_behind_an_occupied_bin_is_refused(self):
        # Validation accepts only P03: the level does not give P01 instead.
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.p02, 1.0, owner_id=self.owner
        )
        with self._retaining(self.p03):
            wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
            self.assertFalse(found)
            self.assertFalse(wizard.location_dest_id)
            self.assertIn(self.p03.display_name, wizard.message)
            # Scanning the label again gives the same refusal: the only way
            # out is another location retained by the control sheet.
            self.assertNotIn("scan the level label", wizard.message)
            self.assertIn("control sheet retain another location", wizard.message)
            # Nor is it proposed: « Utiliser la proposition » would prove it.
            self.assertFalse(wizard.wms_suggested_location_id)
            self.assertIn(self.p03.display_name, wizard.wms_suggestion_reason)

    def test_a_retained_position_on_a_level_holding_other_goods_is_not_proposed(self):
        self.env["stock.quant"]._update_available_quantity(
            self.other_product, self.p01, 1.0, owner_id=self.owner
        )
        with self._retaining(self.p03):
            wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
            self.assertFalse(wizard.wms_suggested_location_id)
            self.assertIn(
                self.other_product.display_name, wizard.wms_suggestion_reason
            )

    def _proposal_taken(self, location):
        """The proposal taken on the scan screen; the caller patches the
        control sheet's retained position, if any, around it."""
        wizard = self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_type_code": "incoming",
                "result_package_id": self.package.id,
                "owner_id": self.owner.id,
            }
        )
        self.assertEqual(wizard.wms_suggested_location_id, location)
        wizard.action_wms_use_suggestion()
        # The last code read: without one, the refusal goes to the bus, not
        # to the screen's message field.
        wizard.barcode = self.package.name
        return wizard

    def test_the_proposal_taken_is_confirmed_as_it_stands(self):
        with self._retaining(self.p02):
            wizard = self._proposal_taken(self.p02)
            self.assertTrue(wizard._wms_confirm_level(), wizard.message)
        self.assertEqual(wizard.location_dest_id, self.p02)

    def test_the_proposal_taken_is_checked_again_at_confirmation(self):
        # Between the proposal taken and the confirmation, P01 is filled:
        # P02 can no longer be reached from the corridor.
        with self._retaining(self.p02):
            wizard = self._proposal_taken(self.p02)
            self.env["stock.quant"]._update_available_quantity(
                self.product, self.p01, 1.0, owner_id=self.owner
            )
            self.assertFalse(wizard._wms_confirm_level())
        self.assertEqual(wizard.message_type, "more_match")
        self.assertIn("LS-R01-E1", wizard.message)

    def test_the_proposal_taken_refuses_goods_arrived_meanwhile(self):
        with self._retaining(self.p02):
            wizard = self._proposal_taken(self.p02)
            self.env["stock.quant"]._update_available_quantity(
                self.other_product, self.p03, 1.0, owner_id=self.owner
            )
            self.assertFalse(wizard._wms_confirm_level())
        self.assertIn(self.other_product.display_name, wizard.message)

    def test_an_engine_proposal_taken_follows_the_level_at_confirmation(self):
        # Not retained by a control sheet: P03 occupied, the engine proposes
        # P02; P03 is freed before the confirmation, the level now takes P03.
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(
            self.product, self.p03, 1.0, owner_id=self.owner
        )
        engine_class = type(self.env["wms.location.engine"])
        with (
            self._retaining(self.env["stock.location"]),
            patch.object(engine_class, "suggest_locations", return_value=self.p02),
        ):
            wizard = self._proposal_taken(self.p02)
            Quant._update_available_quantity(
                self.product, self.p03, -1.0, owner_id=self.owner
            )
            self.p03.invalidate_recordset()
            self.assertFalse(wizard._wms_confirm_level())
        self.assertIn(self.p03.display_name, wizard.message)
        self.assertIn("LS-R01-E1", wizard.message)

    def test_a_destination_moved_to_another_level_is_checked(self):
        # The label of E1 scanned, then a bin of another rack set by hand:
        # that bin's level is checked, rule (i) included.
        self.env["wms.location.generator"].create(
            {
                "chamber_id": self.p01.location_id.location_id.id,
                "rack_start": 2,
                "rack_count": 1,
                "level_count": 1,
                "depth_to": 3,
                "storage_category_id": self.p01.storage_category_id.id,
            }
        )._wms_generate()
        other = self.env["stock.location"]._wms_level_bins("LS-R02-E1")
        package, lots = self._two_lot_package()
        wizard = self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_type_code": "incoming",
                "result_package_id": package.id,
                "owner_id": self.owner.id,
                "barcode": package.name,
                "wms_level_label": "LS-R01-E1",
            }
        )
        wizard.location_dest_id = other.sorted("wms_depth_position")[-1]
        self.assertFalse(wizard._wms_confirm_level())
        self.assertIn("NIV-LOT-B", wizard.message)

    def _two_lot_package(self):
        lots = self.env["stock.lot"].create(
            [
                {"name": name, "product_id": self.product.id}
                for name in ("NIV-LOT-A", "NIV-LOT-B")
            ]
        )
        package = self.env["stock.package"].create({"name": "PAL-NIVEAU-2"})
        self.package.wms_pallet_id.copy(
            {
                "package_id": package.id,
                "carton_qty": 2,
                "lot_line_ids": [
                    (0, 0, {"lot_id": lot.id, "carton_qty": 1}) for lot in lots
                ],
            }
        )
        return package, lots

    def test_a_pallet_of_several_lots_is_refused_by_the_level_scan(self):
        # Rule (i), 28 October 2026.
        package, lots = self._two_lot_package()
        wizard, found = self._scan(
            "LS-R01-E1", owner_id=self.owner.id, result_package_id=package.id
        )
        self.assertFalse(found)
        self.assertFalse(wizard.location_dest_id)
        self.assertIn("NIV-LOT-B", wizard.message)

    def test_a_pallet_of_several_lots_is_refused_at_confirmation(self):
        # A plan position set by hand is checked at confirmation too.
        package, lots = self._two_lot_package()
        wizard = self.env["wiz.stock.barcodes.read.picking"].new(
            {
                "picking_type_code": "incoming",
                "result_package_id": package.id,
                "owner_id": self.owner.id,
                "barcode": package.name,
            }
        )
        wizard.location_dest_id = self.p03
        self.assertFalse(wizard._wms_confirm_level())
        self.assertIn("NIV-LOT-B", wizard.message)

    def test_a_retained_position_still_free_is_proposed(self):
        with self._retaining(self.p02):
            wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
            self.assertEqual(wizard.wms_suggested_location_id, self.p02)

    def test_the_level_of_the_retained_position_still_checks_its_goods(self):
        self.env["stock.quant"]._update_available_quantity(
            self.other_product, self.p03, 1.0, owner_id=self.owner
        )
        with self._retaining(self.p02):
            wizard, found = self._scan("LS-R01-E1", owner_id=self.owner.id)
        self.assertFalse(found)
        self.assertIn(self.other_product.display_name, wizard.message)

    def test_an_unknown_code_is_still_not_found(self):
        wizard, found = self._scan("LS-R09-E1")
        self.assertFalse(found)
        self.assertFalse(wizard.location_dest_id)
        self.assertFalse(wizard.wms_level_label)
