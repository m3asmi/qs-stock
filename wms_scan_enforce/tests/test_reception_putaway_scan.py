# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le scan bloquant au rangement, sur la réception.

Réception en une étape : la palette est rangée sur la réception même, depuis
l'écran de scan du bon d'entrée. Sur un type de réception où « Scan bloquant »
est coché à la main, la validation exige que la palette de destination et
l'emplacement de destination aient été scannés sur l'écran, et que la ligne
n'ait changé ni de palette ni d'emplacement depuis. À la réception, la palette
est le colis de destination de la ligne : elle n'a pas encore de stock.

Le groupe d'options « IN » de ``stock_barcodes`` ne lit ni colis ni, faute
d'étape, l'emplacement de destination : le type armé prend le groupe
« Réception rangée » de ce module, qui lit la palette, l'article, puis
l'emplacement.
"""

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

# Le refus de cette garde, pas celui d'une autre (valeur déclarée, contrôle).
_REFUSAL = "Cannot validate the putaway|Impossible de valider le rangement"
RECEPTION_PUTAWAY_GROUP = (
    "wms_scan_enforce.stock_barcodes_option_group_reception_putaway"
)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestReceptionPutawayScan(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier réception",
                "login": "magasinier.reception.rangement",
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
        cls.supplier_loc = cls.env.ref("stock.stock_location_suppliers")
        cls.product_a.barcode = "EAN-REC-PA-082"
        cls.bin, cls.other_bin = cls.env["stock.location"].create(
            [
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": cls.stock.id,
                    "barcode": barcode,
                }
                for name, barcode in (
                    ("Alvéole E1", "LOC-REC-E1"),
                    ("Alvéole E2", "LOC-REC-E2"),
                )
            ]
        )
        cls.reception_type = cls.env["stock.picking.type"].create(
            {
                "name": "Réception rangée",
                "code": "incoming",
                "sequence_code": "RECPUT",
                "warehouse_id": cls.stock.warehouse_id.id,
                "default_location_src_id": cls.supplier_loc.id,
                "default_location_dest_id": cls.stock.id,
                "barcode_option_group_id": cls.env.ref(RECEPTION_PUTAWAY_GROUP).id,
                "wms_scan_required": True,
            }
        )

    def setUp(self):
        super().setUp()
        if "wms.reception.control" in self.env:
            # La réception y exige sa fiche de contrôle et son circuit
            # d'approbation : test_reception_control_putaway_scan la joue.
            self.skipTest("wms_reception_control est installé")

    # ------------------------------------------------------------------
    # Le geste du réceptionnaire
    # ------------------------------------------------------------------
    def _draft_reception(self):
        vals = {
            "picking_type_id": self.reception_type.id,
            "location_id": self.supplier_loc.id,
            "location_dest_id": self.stock.id,
            "move_ids": [
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "product_uom_qty": 50,
                        "uom_id": self.product_a.uom_id.id,
                        "location_id": self.supplier_loc.id,
                        "location_dest_id": self.stock.id,
                    }
                )
            ],
        }
        # ``wms_reception_valuation``, s'il est installé, exige la valeur
        # déclarée à la confirmation d'une réception.
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 1000
        return self.env["stock.picking"].create(vals)

    def _reception(self):
        """Une réception d'une palette, préparée comme par le contrôle de
        réception : la palette est le colis de destination de la ligne."""
        picking = self._draft_reception()
        picking.action_confirm()
        self.assertEqual(len(picking.move_line_ids), 1)
        pallet = self.env["stock.package"].create({"name": "PAL-REC-082"})
        picking.move_line_ids.result_package_id = pallet
        self.assertFalse(picking.move_line_ids.package_id)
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

    def _scan_pallet_and_product(self, picking):
        screen = self._screen(picking)
        pallet = picking.move_line_ids.result_package_id
        self._read(screen, pallet.name)
        self.assertEqual(screen.result_package_id, pallet, screen.message)
        self.assertFalse(screen.package_id)
        self._read(screen, self.product_a.barcode)
        self.assertEqual(screen.product_id, self.product_a, screen.message)
        return screen

    def _confirm(self, screen):
        screen.product_qty = 50
        self.assertTrue(screen.action_confirm(), screen.message)

    def _scan_pallet_and_location(self, picking, location):
        screen = self._scan_pallet_and_product(picking)
        self._read(screen, location.barcode)
        self.assertEqual(screen.location_dest_id, location, screen.message)
        self._confirm(screen)
        return screen

    def _receive_by_hand(self, picking):
        for line in picking.move_line_ids:
            line.qty_picked = line.quantity_product_uom or 50
        picking.move_ids.picked = True

    # ------------------------------------------------------------------
    # Les cas
    # ------------------------------------------------------------------
    def test_reception_without_scan_is_refused(self):
        picking = self._reception()
        self._receive_by_hand(picking)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_reception_after_scanning_pallet_and_location_passes(self):
        picking = self._reception()
        pallet = picking.move_line_ids.result_package_id
        self._scan_pallet_and_location(picking, self.bin)
        line = picking.move_line_ids.filtered("quantity")
        self.assertEqual(len(line), 1)
        self.assertEqual(line.location_dest_id, self.bin)
        self.assertEqual(
            (line.wms_scan_package_id, line.wms_scan_location_dest_id),
            (pallet, self.bin),
        )
        self.assertEqual(line.result_package_id, pallet)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(pallet.location_id, self.bin)
        self.assertEqual(pallet.quant_ids.location_id, self.bin)
        self.assertEqual(sum(pallet.quant_ids.mapped("quantity")), 50)

    def test_reception_with_location_typed_is_refused(self):
        """La palette scannée, l'emplacement saisi à la main : refusé."""
        picking = self._reception()
        screen = self._scan_pallet_and_product(picking)
        screen.manual_entry = True
        screen.location_dest_id = self.bin
        self._confirm(screen)
        self.assertFalse(picking.move_line_ids.wms_scan_location_dest_id)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_reception_destination_changed_after_scan_is_refused(self):
        """Une autre alvéole saisie après le scan : la palette n'y a pas été
        scannée."""
        picking = self._reception()
        self._scan_pallet_and_location(picking, self.bin)
        picking.move_line_ids.filtered("quantity").location_dest_id = self.other_bin
        with self.assertRaisesRegex(UserError, _REFUSAL):
            picking.button_validate()

    def test_reception_into_another_pallet_after_scan_is_refused(self):
        picking = self._reception()
        self._scan_pallet_and_location(picking, self.bin)
        other = self.env["stock.package"].create({"name": "PAL-REC-082-Q"})
        picking.move_line_ids.filtered("quantity").result_package_id = other
        with self.assertRaisesRegex(UserError, _REFUSAL):
            picking.button_validate()

    def test_reception_without_destination_pallet_is_refused(self):
        """Sans palette de destination, rien ne dit ce qui a été rangé."""
        picking = self._reception()
        self._scan_pallet_and_location(picking, self.bin)
        picking.move_line_ids.result_package_id = False
        with self.assertRaisesRegex(UserError, _REFUSAL):
            picking.button_validate()

    def test_reception_draft_without_lines_is_refused(self):
        """Une réception sans ligne serait préparée puis validée sans scan."""
        picking = self._draft_reception()
        self.assertFalse(picking.move_line_ids)
        with self.assertRaisesRegex(UserError, _REFUSAL):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")

    def test_reception_flag_off_passes_without_scan(self):
        self.reception_type.wms_scan_required = False
        picking = self._reception()
        self._receive_by_hand(picking)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
