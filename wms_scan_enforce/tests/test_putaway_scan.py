# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le scan bloquant au rangement.

Au rangement, rien ne vérifiait que la palette posée était bien à
l'emplacement saisi. Sur un type d'opération interne où « Scan bloquant » est
coché, la validation exige que la palette et l'emplacement de destination
aient été scannés sur l'écran de scan, et que la ligne n'ait pas changé
d'emplacement ou de palette depuis. Décoché, rien ne change ; la sortie garde
sa règle.

Le décor vient de ``wms_outbound_request`` : des palettes posées dans une
allée, qui tient lieu ici de zone de réception.
"""

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class PutawayScanCase(OutboundRequestCase):
    """Le décor et les gestes du rangement armé, sans cas : repris par
    ``test_scanner_unavailable`` sans rejouer les cas de ce fichier."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier rangement",
                "login": "magasinier.rangement",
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
        cls.bin, cls.other_bin = cls.env["stock.location"].create(
            [
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": cls.stock.id,
                    "barcode": barcode,
                }
                for name, barcode in (
                    ("Alvéole R1", "LOC-PUT-R1"),
                    ("Alvéole R2", "LOC-PUT-R2"),
                )
            ]
        )
        warehouse = cls.stock.warehouse_id
        cls.putaway_type = cls.env["stock.picking.type"].create(
            {
                "name": "Rangement",
                "code": "internal",
                "sequence_code": "PUT",
                "warehouse_id": warehouse.id,
                "default_location_src_id": cls.shelf.id,
                "default_location_dest_id": cls.stock.id,
                "barcode_option_group_id": cls.env.ref(
                    "stock_barcodes.stock_barcodes_option_group_picking_internal"
                ).id,
                "wms_scan_required": True,
            }
        )

    # ------------------------------------------------------------------
    # Le geste du cariste
    # ------------------------------------------------------------------
    def _putaway(self):
        """Un rangement réservé d'une palette entière de l'allée vers le stock."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.putaway_type.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product_a.id,
                            "product_uom_qty": 50,
                            "uom_id": self.product_a.uom_id.id,
                            "location_id": self.shelf.id,
                            "location_dest_id": self.stock.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        self.assertEqual(len(picking.move_line_ids.package_id), 1)
        return picking

    def _screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _read(self, screen, barcode):
        """Lire un code, comme le fait le client web."""
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _scan_pallet_and_location(self, picking, location):
        screen = self._screen(picking)
        package = picking.move_line_ids.package_id
        self._read(screen, package.name)
        self.assertEqual(screen.package_id, package, screen.message)
        self._read(screen, location.barcode)
        if screen.move_line_ids.filtered("barcode_scanned"):
            return screen
        # L'écran attend une confirmation : la quantité est celle de la palette.
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        return screen

    def _pick_by_hand(self, picking):
        for line in picking.move_line_ids:
            line.qty_picked = line.quantity_product_uom
        picking.move_ids.picked = True


class TestPutawayScan(PutawayScanCase):
    # ------------------------------------------------------------------
    # Les cas
    # ------------------------------------------------------------------
    def test_putaway_without_scan_is_refused(self):
        picking = self._putaway()
        self._pick_by_hand(picking)
        with self.assertRaises(UserError):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_putaway_marked_scanned_without_location_scan_is_refused(self):
        """Le seul drapeau de scan de la ligne ne dit pas où la palette est posée."""
        picking = self._putaway()
        self._pick_by_hand(picking)
        picking.move_line_ids.barcode_scanned = True
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_putaway_with_location_typed_is_refused(self):
        """La palette scannée, l'emplacement saisi à la main : refusé."""
        picking = self._putaway()
        screen = self._screen(picking)
        package = picking.move_line_ids.package_id
        self._read(screen, package.name)
        screen.manual_entry = True
        screen.location_dest_id = self.bin
        screen.product_qty = 50
        screen.action_confirm()
        self._pick_by_hand(picking)
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_putaway_after_scanning_pallet_and_location_passes(self):
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        self._scan_pallet_and_location(picking, self.bin)
        self.assertEqual(picking.move_line_ids.location_dest_id, self.bin)
        self.assertEqual(
            (
                picking.move_line_ids.wms_scan_package_id,
                picking.move_line_ids.wms_scan_location_dest_id,
            ),
            (package, self.bin),
        )
        # Le scan d'une palette entière la garde pour colis de destination.
        self.assertEqual(picking.move_line_ids.result_package_id, package)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, self.bin)
        self.assertEqual(package.quant_ids.location_id, self.bin)

    def test_putaway_with_empty_result_package_is_refused(self):
        """Sans colis de destination, la palette scannée serait dépaquetée."""
        picking = self._putaway()
        self._scan_pallet_and_location(picking, self.bin)
        picking.move_line_ids.result_package_id = False
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_putaway_draft_without_lines_is_refused(self):
        """Un rangement sans réservation serait réservé puis validé sans scan."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.putaway_type.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product_a.id,
                            "product_uom_qty": 50,
                            "uom_id": self.product_a.uom_id.id,
                            "location_id": self.shelf.id,
                            "location_dest_id": self.stock.id,
                        }
                    )
                ],
            }
        )
        self.assertFalse(picking.move_line_ids)
        with self.assertRaises(UserError):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_putaway_destination_changed_after_scan_is_refused(self):
        """Une autre alvéole saisie après le scan : la palette n'y a pas été scannée."""
        picking = self._putaway()
        self._scan_pallet_and_location(picking, self.bin)
        picking.move_line_ids.location_dest_id = self.other_bin
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_putaway_into_another_package_after_scan_is_refused(self):
        """Le stock part dans le colis de destination : un autre colis n'est
        pas la palette scannée."""
        picking = self._putaway()
        self._scan_pallet_and_location(picking, self.bin)
        other = self.env["stock.package"].create({"name": "PACK-PUT-Q"})
        picking.move_line_ids.result_package_id = other
        self.assertEqual(picking.move_line_ids.location_dest_id, self.bin)
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_context_defaults_never_set_the_scan_evidence(self):
        """Odoo remplit les champs absents depuis les clés ``default_`` du
        contexte : l'écran ouvert avec une palette et un emplacement
        « scannés » dans le contexte naît sans eux."""
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        action = (
            picking.with_user(self.picker)
            .with_context(
                default_wms_scanned_package_id=package.id,
                default_wms_scanned_location_dest_id=self.bin.id,
            )
            .action_barcode_scan()
        )
        screen = self.env["wiz.stock.barcodes.read.picking"].browse(action["res_id"])
        self.assertFalse(screen.wms_scanned_package_id)
        self.assertFalse(screen.wms_scanned_location_dest_id)

    def test_personal_defaults_never_set_the_scan_evidence(self):
        """Une valeur par défaut personnelle (``ir.default``) que le cariste
        pose pour lui-même ne pose pas davantage la palette ni l'emplacement
        « scannés » : l'écran naît sans eux."""
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        defaults = self.env["ir.default"].with_user(self.picker)
        model = "wiz.stock.barcodes.read.picking"
        defaults.set(model, "wms_scanned_package_id", package.id, user_id=True)
        defaults.set(model, "wms_scanned_location_dest_id", self.bin.id, user_id=True)
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = self.env[model].browse(action["res_id"])
        self.assertFalse(screen.wms_scanned_package_id)
        self.assertFalse(screen.wms_scanned_location_dest_id)

    def test_scan_screen_evidence_is_written_by_the_scan_only(self):
        """Écrire sur l'écran la palette ou l'emplacement « scannés » est
        refusé, et la confirmation qui suit ne note rien sur la ligne."""
        picking = self._putaway()
        screen = self._screen(picking)
        package = picking.move_line_ids.package_id
        self._read(screen, package.name)
        with self.assertRaises(AccessError):
            screen.write({"wms_scanned_location_dest_id": self.bin.id})
        other = self.env["stock.package"].create({"name": "PACK-PUT-FORGED"})
        with self.assertRaises(AccessError):
            screen.write({"wms_scanned_package_id": other.id})
        with self.assertRaises(AccessError):
            screen.write({"wms_scanned_package_id": False})
        # La valeur que le scan a posée se réécrit telle quelle : c'est ce que
        # fait ``action_confirm`` avec tout le cache de l'écran.
        screen.write({"wms_scanned_package_id": package.id})
        screen.manual_entry = True
        screen.location_dest_id = self.bin
        screen.product_qty = 50
        screen.action_confirm()
        self.assertFalse(picking.move_line_ids.wms_scan_location_dest_id)
        self._pick_by_hand(picking)
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_manual_mode_after_both_scans_keeps_the_evidence(self):
        """Passer en saisie manuelle après les deux scans ne perd pas la preuve."""
        self.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        ).is_manual_confirm = True
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        screen = self._screen(picking)
        self._read(screen, package.name)
        # Une quantité changée : le scan de la destination n'enregistre pas la
        # palette (décision du 12 novembre 2026).
        screen.product_qty = 40
        self._read(screen, self.bin.barcode)
        self.assertEqual(screen.location_dest_id, self.bin, screen.message)
        self.assertFalse(
            picking.move_line_ids.filtered("barcode_scanned"),
            "la confirmation attend le magasinier",
        )
        screen.manual_entry = True
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            (
                picking.move_line_ids.wms_scan_package_id,
                picking.move_line_ids.wms_scan_location_dest_id,
            ),
            (package, self.bin),
        )
        self.assertEqual(picking.move_line_ids.result_package_id, package)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, self.bin)

    def _assert_putaway_proven(self, picking, package, location):
        self.assertEqual(
            (
                picking.move_line_ids.wms_scan_package_id,
                picking.move_line_ids.wms_scan_location_dest_id,
            ),
            (package, location),
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, location)

    def test_a_destination_worth_a_scan_counts_as_scanned(self):
        """Un geste qui vaut le scan de la destination (un niveau résolu, une
        proposition prise : ``wms_scan_suggestion``) la note par le crochet,
        et la validation passe."""
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        screen = self._screen(picking)
        self._read(screen, package.name)
        screen.location_dest_id = self.bin
        screen._wms_note_scanned_destination()
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        self._assert_putaway_proven(picking, package, self.bin)

    def _scan_then_move_destination(self, scan_location):
        """La palette scannée, la destination scannée ou saisie, puis déplacée
        par Odoo vers l'autre alvéole avant la confirmation."""
        self.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        ).is_manual_confirm = True
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        screen = self._screen(picking)
        self._read(screen, package.name)
        # Une quantité changée : le scan de la destination n'enregistre pas la
        # palette (décision du 12 novembre 2026).
        screen.product_qty = 40
        if scan_location:
            self._read(screen, self.bin.barcode)
        else:
            screen.location_dest_id = self.bin
        self.assertEqual(screen.location_dest_id, self.bin, screen.message)
        screen.location_dest_id = self.other_bin
        screen._wms_note_scanned_destination(replaced=self.bin)
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)
        return picking, package

    def test_a_scanned_destination_moved_by_odoo_keeps_its_proof(self):
        picking, package = self._scan_then_move_destination(scan_location=True)
        self._assert_putaway_proven(picking, package, self.other_bin)

    def test_a_typed_destination_moved_by_odoo_is_still_not_scanned(self):
        picking, _package = self._scan_then_move_destination(scan_location=False)
        self.assertFalse(picking.move_line_ids.wms_scan_location_dest_id)
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_scanned_pallet_and_location_are_written_by_the_scan_only(self):
        picking = self._putaway()
        line = picking.move_line_ids
        with self.assertRaises(AccessError):
            line.write(
                {
                    "wms_scan_package_id": line.package_id.id,
                    "wms_scan_location_dest_id": line.location_dest_id.id,
                }
            )

    def test_putaway_flag_off_passes_without_scan(self):
        self.putaway_type.wms_scan_required = False
        picking = self._putaway()
        self._pick_by_hand(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    # ------------------------------------------------------------------
    # Le type d'opération d'un bon armé
    # ------------------------------------------------------------------
    def _internal_type(self, name, code, armed):
        return self.env["stock.picking.type"].create(
            {
                "name": name,
                "code": "internal",
                "sequence_code": code,
                "warehouse_id": self.stock.warehouse_id.id,
                "default_location_src_id": self.shelf.id,
                "default_location_dest_id": self.stock.id,
                "wms_scan_required": armed,
            }
        )

    def test_operator_cannot_move_armed_putaway_to_unarmed_type(self):
        """Passé sur un type interne non armé, le rangement se validerait
        sans scan : refusé au magasinier, quel que soit l'état du bon."""
        unarmed = self._internal_type("Transfert interne", "INT-FREE", False)
        picking = self._putaway()
        with self.assertRaises(AccessError):
            picking.with_user(self.picker).write({"picking_type_id": unarmed.id})
        self.assertEqual(picking.picking_type_id, self.putaway_type)
        draft = picking.copy()
        self.assertEqual(draft.state, "draft")
        with self.assertRaises(AccessError):
            draft.with_user(self.picker).picking_type_id = unarmed

    def test_operator_can_move_armed_putaway_to_another_armed_type(self):
        armed = self._internal_type("Rangement bis", "PUT-BIS", True)
        picking = self._putaway()
        picking.with_user(self.picker).write({"picking_type_id": armed.id})
        self.assertEqual(picking.picking_type_id, armed)
        self._pick_by_hand(picking)
        with self.assertRaises(UserError):
            picking.button_validate()

    def test_operator_can_arm_an_unarmed_transfer(self):
        unarmed = self._internal_type("Transfert interne", "INT-FREE", False)
        picking = self._putaway()
        picking.write({"picking_type_id": unarmed.id})
        picking.with_user(self.picker).write({"picking_type_id": self.putaway_type.id})
        self.assertEqual(picking.picking_type_id, self.putaway_type)

    def test_stock_manager_can_move_armed_putaway_to_unarmed_type(self):
        """Le responsable, qui peut déjà désarmer le type, peut changer le bon."""
        manager = self.env["res.users"].create(
            {
                "name": "Responsable rangement",
                "login": "responsable.rangement",
                "group_ids": [
                    Command.set([self.env.ref("stock.group_stock_manager").id])
                ],
            }
        )
        unarmed = self._internal_type("Transfert interne", "INT-FREE", False)
        picking = self._putaway()
        picking.with_user(manager).write({"picking_type_id": unarmed.id})
        self.assertEqual(picking.picking_type_id, unarmed)

    def test_putaway_refusal_holds_under_superuser(self):
        """Comme à la sortie, la garde de la validation vaut aussi sous sudo."""
        picking = self._putaway()
        self._pick_by_hand(picking)
        with self.assertRaises(UserError):
            picking.sudo().button_validate()
