# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Le rappel de rangement ne sonne pas comme un succès (tâche 542).

Une palette d'une réception contrôlée, scannée ailleurs qu'à l'emplacement
que retient sa fiche : la ligne est enregistrée, puis l'écran rappelle où la
ranger (``wms_scan_enforce``, ``action_confirm``) ; la validation la
refuserait sinon. Le cariste qui n'entend que la cloche du succès range la
palette au mauvais endroit.
"""

from datetime import date, datetime

from odoo.fields import Command
from odoo.tests import Form, tagged

from odoo.addons.wms_reception_listing.tests.common import (
    ReceptionListingCase,
    make_xlsx,
)

from .common import record_sounds

HEADER = [
    "client_ref", "product_ref", "designation", "quantity", "pallet_ref",
    "cartons/palette", "lot", "dlc", "valeur declaree",
]


@tagged("post_install", "-at_install")
class TestPutawayReminderSound(ReceptionListingCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product_a.write({"tracking": "lot", "barcode": "EAN-542-PA"})
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Cariste rappel sonore",
                "login": "cariste.rappel.sonore",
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
        stock = cls.env.ref("stock.stock_location_stock")
        cls.bin, cls.other_bin = cls.env["stock.location"].create(
            [
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": stock.id,
                    "barcode": barcode,
                }
                for name, barcode in (
                    ("Alvéole 542-A", "LOC-542-A"),
                    ("Alvéole 542-B", "LOC-542-B"),
                )
            ]
        )

    def _controlled_reception(self):
        listing = self._import(
            make_xlsx(
                [
                    HEADER,
                    [
                        "542-1", "PA-001", "Produit A", 60, "PAL-542-1", 60,
                        "L-542-1", date(2027, 3, 31), 1000,
                    ],
                ]
            ),
            "rappel.xlsx",
        )
        listing.action_confirm()
        picking = listing.picking_id
        picking.picking_type_id.write(
            {
                "wms_scan_required": True,
                "barcode_option_group_id": self.env.ref(
                    "wms_scan_enforce.stock_barcodes_option_group_reception_putaway"
                ).id,
            }
        )
        picking.action_confirm()
        action = picking.action_wms_control_reception()
        form = Form(
            self.env["wms.reception.control"].with_context(**action["context"])
        )
        form.truck_plate = "54200-A-1"
        form.arrival_datetime = datetime(2026, 11, 13, 8, 0)
        control = form.save()
        control.line_ids.write({"validated_location_id": self.bin.id})
        return picking, listing.line_ids.pallet_id

    def _read(self, screen, barcode):
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _confirm_at(self, location):
        """Scanner la palette, l'article, le lot et ``location``, puis
        enregistrer : ``(écran, sons envoyés à l'enregistrement)``."""
        picking, pallet = self._controlled_reception()
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        for barcode in (
            pallet.package_id.name,
            self.product_a.barcode,
            "L-542-1",
            location.barcode,
        ):
            self._read(screen, barcode)
        self.assertEqual(screen.location_dest_id, location, screen.message)
        screen.product_qty = 60
        with record_sounds(self.env) as sounds:
            self.assertTrue(screen.action_confirm(), screen.message)
        return screen, sounds

    def test_the_putaway_reminder_does_not_ring_as_a_success(self):
        screen, sounds = self._confirm_at(self.other_bin)
        self.assertIn(self.bin.display_name, screen.message)
        # The reminder stays an indication (violet band), heard as an error
        # alone: never the bell of the save before it.
        self.assertEqual(screen.message_type, "info_page")
        self.assertEqual(sounds, ["ko"])

    def test_the_reminder_after_an_automatic_confirmation_rings_one_error(self):
        """Sans confirmation manuelle, le scan de l'emplacement enregistre la
        ligne : la lecture (la cloche d'OCA) et le rappel tiennent dans le
        même appel, qui ne doit sonner qu'une erreur."""
        picking, pallet = self._controlled_reception()
        picking.picking_type_id.barcode_option_group_id.is_manual_confirm = False
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-542-1"):
            self._read(screen, barcode)
        # The quantity entered, the location scan completes the screen.
        screen.product_qty = 60
        with record_sounds(self.env) as sounds:
            self._read(screen, self.other_bin.barcode)
        self.assertTrue(
            picking.move_line_ids.filtered("barcode_scanned"), screen.message
        )
        self.assertIn(self.bin.display_name, screen.message)
        self.assertEqual(screen.message_type, "info_page")
        self.assertEqual(sounds, ["ko"])

    def test_a_pallet_stored_where_its_sheet_retains_rings_a_success(self):
        """The location the sheet retains, scanned on the sheet's quantity,
        saves the line (decision of 12 November 2026): the read and the save
        ring one bell."""
        picking, pallet = self._controlled_reception()
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        for barcode in (pallet.package_id.name, self.product_a.barcode, "L-542-1"):
            self._read(screen, barcode)
        self.assertEqual(screen.product_qty, 60, screen.message)
        with record_sounds(self.env) as sounds:
            self._read(screen, self.bin.barcode)
        self.assertEqual(
            picking.move_line_ids.filtered("barcode_scanned").wms_scan_location_dest_id,
            self.bin,
            screen.message,
        )
        self.assertNotIn("control sheet retains", screen.message or "")
        self.assertEqual(sounds, ["ok"])
