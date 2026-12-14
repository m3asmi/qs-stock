# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Au transfert interne armé, la palette entière s'enregistre au scan de sa
destination (décision de Rachid du 12 novembre 2026, réorganisation du client).

La sortie compte déjà une palette entière à son scan
(``_wms_whole_pallet_counted_at_scan``). Au transfert interne, la palette se
scanne, puis sa destination : quand le transfert prévoit la palette entière,
ce second scan l'enregistre, par le chemin d'« Enregistrer ». Une palette
prise en partie, une quantité changée, une destination tapée, choisie ou
reprise de la proposition attendent « Enregistrer ».
"""

from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

from odoo.fields import Command
from odoo.tests import tagged

from .test_putaway_scan import PutawayScanCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestInternalWholePalletAtDestination(PutawayScanCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.option_group = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        )
        cls.option_group.is_manual_confirm = True

    @contextmanager
    def _record_sounds(self):
        """Les sons envoyés pendant le bloc, dans l'ordre : ``["ok"]``…"""
        sounds = []
        bus_class = type(self.env["bus.bus"])
        send = bus_class._sendone

        def recording(bus, target, notification_type, message):
            if notification_type == "stock_barcodes_sound":
                sounds.append(message["sound"])
            return send(bus, target, notification_type, message)

        with patch.object(bus_class, "_sendone", recording):
            yield sounds

    def _scanned_lines(self, picking):
        return picking.move_line_ids.filtered("barcode_scanned")

    def _read_pallet(self, picking):
        screen = self._screen(picking)
        package = picking.move_line_ids.package_id
        self._read(screen, package.name)
        self.assertEqual(screen.package_id, package, screen.message)
        return screen, package

    def _assert_ready_for_the_next_pallet(self, screen):
        self.assertFalse(screen.package_id)
        self.assertFalse(screen.location_dest_id)
        self.assertFalse(screen.wms_scanned_package_id)
        self.assertFalse(screen.wms_scanned_location_dest_id)

    # ------------------------------------------------------------------
    # La palette entière
    # ------------------------------------------------------------------
    def test_a_whole_pallet_is_saved_when_its_destination_is_scanned(self):
        picking = self._putaway()
        screen, package = self._read_pallet(picking)
        self.assertEqual(screen.product_qty, 50)
        self.assertFalse(self._scanned_lines(picking), "la palette seule ne prend rien")
        with self._record_sounds() as sounds:
            self._read(screen, self.bin.barcode)
        line = picking.move_line_ids
        self.assertEqual(self._scanned_lines(picking), line, screen.message)
        self.assertEqual(
            (
                line.qty_picked,
                line.location_dest_id,
                line.result_package_id,
                line.wms_scan_package_id,
                line.wms_scan_location_dest_id,
            ),
            (50, self.bin, package, package, self.bin),
        )
        self.assertEqual(sounds, ["ok"], "la lecture et l'enregistrement : un son")
        self._assert_ready_for_the_next_pallet(screen)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, self.bin)

    def _two_lot_transfer(self):
        """Une réorganisation d'une palette de deux lots, posée comme le fait
        l'outil d'Odoo : la palette entière, une ligne réservée par lot, vers
        la destination que la ligne du plan retient."""
        product = self._make_product("Article Deux Lots 548", "PM-548")
        product.tracking = "lot"
        lots = self.env["stock.lot"].create(
            [{"name": name, "product_id": product.id} for name in ("L548-A", "L548-B")]
        )
        package = self.env["stock.package"].create({"name": "PACK-548-PML"})
        self.env["stock.quant"].create(
            [
                {
                    "product_id": product.id,
                    "location_id": self.shelf.id,
                    "quantity": 20,
                    "package_id": package.id,
                    "lot_id": lot.id,
                    "owner_id": self.alpha.id,
                }
                for lot in lots
            ]
        )
        pallet = self.env["wms.pallet"].create(
            {
                "owner_id": self.alpha.id,
                "product_id": product.id,
                "sanitary_category_id": self.category.id,
                "carton_qty": 40,
                "dimension_id": self.dimension.id,
                "package_id": package.id,
                "lot_line_ids": [
                    Command.create(
                        {
                            "carton_qty": 20,
                            "expiry_date": date(2027, 5, 1),
                            "lot_id": lot.id,
                        }
                    )
                    for lot in lots
                ],
            }
        )
        pallet.state = "stored"
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.putaway_type.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.bin.id,
                "owner_id": self.alpha.id,
            }
        )
        picking.action_add_entire_packs(package.ids)
        for move in picking.move_ids:
            move.product_uom_qty = sum(move.move_line_ids.mapped("quantity"))
        picking.action_confirm()
        return picking, package

    def test_a_two_lot_pallet_is_saved_when_its_destination_is_scanned(self):
        picking, package = self._two_lot_transfer()
        screen = self._screen(picking)
        self._read(screen, package.name)
        self.assertEqual(screen.product_qty, 40, screen.message)
        self._read(screen, self.bin.barcode)
        self.assertEqual(
            sorted(
                (
                    line.lot_id.name,
                    line.qty_picked,
                    line.location_dest_id,
                    line.result_package_id,
                    line.wms_scan_package_id,
                    line.wms_scan_location_dest_id,
                )
                for line in picking.move_line_ids
            ),
            [
                ("L548-A", 20, self.bin, package, package, self.bin),
                ("L548-B", 20, self.bin, package, package, self.bin),
            ],
            screen.message,
        )
        self._assert_ready_for_the_next_pallet(screen)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(package.location_id, self.bin)

    # ------------------------------------------------------------------
    # La palette prise en partie, la quantité changée
    # ------------------------------------------------------------------
    def _assert_awaits_save(self, picking, screen, location):
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertEqual(screen.location_dest_id, location)

    def _planned(self, quantity):
        """Un rangement réservé de ``quantity`` des 50 cartons de la palette."""
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.putaway_type.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product_a.id,
                            "product_uom_qty": quantity,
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
        return picking

    def _scan_untouched(self, picking, stock=50):
        """Palette puis destination, la quantité de l'écran laissée telle
        quelle : seule la règle de la palette entière peut retenir."""
        screen, package = self._read_pallet(picking)
        self.assertEqual(screen.product_qty, stock, "la quantité de la palette")
        self._read(screen, self.bin.barcode)
        self._assert_awaits_save(picking, screen, self.bin)
        return screen, package

    def test_a_partial_pallet_awaits_save(self):
        """Le transfert ne prévoit que 30 des 50 cartons de la palette."""
        picking = self._planned(30)
        self.assertEqual(picking.move_line_ids.quantity, 30)
        self._scan_untouched(picking)

    def test_a_pallet_holding_less_than_planned_awaits_save(self):
        """Le transfert réserve la palette entière (50), puis 20 cartons en
        sortent : la ligne garde 50 et la palette pour colis de destination,
        mais la palette n'en tient plus que 30, que l'écran montre."""
        picking = self._putaway()
        line = picking.move_line_ids
        package = line.package_id
        self.assertEqual(line.result_package_id, package)
        quant = package.quant_ids.filtered(lambda quant: quant.quantity > 0)
        self.env["stock.quant"]._update_available_quantity(
            self.product_a,
            self.shelf,
            -20,
            lot_id=quant.lot_id,
            package_id=package,
            owner_id=quant.owner_id,
        )
        self.assertEqual(line.quantity, 50)
        self._scan_untouched(picking, stock=30)

    def test_a_pallet_partly_reserved_by_another_transfer_awaits_save(self):
        """20 cartons de la palette sont réservés sur un autre transfert, les
        30 autres sur celui-ci."""
        other = self._planned(20)
        picking = self._planned(30)
        package = other.move_line_ids.package_id
        self.assertEqual(picking.move_line_ids.package_id, package)
        self.assertEqual(picking.move_line_ids.quantity, 30)
        self._scan_untouched(picking)
        self.assertFalse(other.move_line_ids.filtered("barcode_scanned"))

    def test_a_pallet_also_reserved_by_another_transfer_awaits_save(self):
        """Le transfert prévoit la palette entière, mais un autre transfert
        en réserve aussi une part : la palette n'est pas à lui seul."""
        picking = self._putaway()
        package = picking.move_line_ids.package_id
        other = self._planned(20)
        other.move_ids.move_line_ids.unlink()
        self.env["stock.move.line"].create(
            {
                "move_id": other.move_ids.id,
                "picking_id": other.id,
                "product_id": self.product_a.id,
                "uom_id": self.product_a.uom_id.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.stock.id,
                "package_id": package.id,
                "owner_id": picking.move_line_ids.owner_id.id,
                "quantity": 20,
            }
        )
        self.assertGreater(sum(package.quant_ids.mapped("reserved_quantity")), 50)
        self._scan_untouched(picking)

    def test_a_changed_quantity_awaits_save(self):
        picking = self._putaway()
        screen, _package = self._read_pallet(picking)
        screen.product_qty = 40
        self._read(screen, self.bin.barcode)
        self._assert_awaits_save(picking, screen, self.bin)

    # ------------------------------------------------------------------
    # La saisie manuelle
    # ------------------------------------------------------------------
    def test_a_destination_scanned_in_manual_entry_awaits_save(self):
        picking = self._putaway()
        screen, _package = self._read_pallet(picking)
        screen.manual_entry = True
        self._read(screen, self.bin.barcode)
        self._assert_awaits_save(picking, screen, self.bin)

    def test_a_typed_destination_awaits_save(self):
        """La destination tapée avant la palette : le scan de la palette, qui
        complète l'écran, ne l'enregistre pas, la destination n'ayant pas été
        scannée."""
        picking = self._putaway()
        screen = self._screen(picking)
        package = picking.move_line_ids.package_id
        screen.location_dest_id = self.bin
        self._read(screen, package.name)
        self.assertEqual(
            (screen.package_id, screen.message_type), (package, "info"), screen.message
        )
        self.assertFalse(screen.wms_scanned_location_dest_id)
        self._assert_awaits_save(picking, screen, self.bin)

    def test_a_destination_worth_a_scan_outside_a_scan_awaits_save(self):
        """« Utiliser la proposition » (``wms_scan_suggestion``) note la
        destination par le crochet, hors de tout scan : rien ne s'enregistre,
        ni à ce geste, ni au scan suivant de cette même destination, qui ne
        pose pas la preuve ; « Enregistrer » prend la palette avec ses deux
        preuves."""
        picking = self._putaway()
        screen, package = self._read_pallet(picking)
        screen.location_dest_id = self.bin
        screen._wms_note_scanned_destination()
        self._assert_awaits_save(picking, screen, self.bin)
        self._read(screen, self.bin.barcode)
        self.assertEqual(
            (screen.message_type, screen.wms_scanned_location_dest_id),
            ("info", self.bin),
            screen.message,
        )
        self._assert_awaits_save(picking, screen, self.bin)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            (
                picking.move_line_ids.wms_scan_package_id,
                picking.move_line_ids.wms_scan_location_dest_id,
            ),
            (package, self.bin),
        )

    def test_an_unarmed_internal_transfer_saves_without_proofs(self):
        """Le type interne du client, qui porte ses réorganisations, n'est pas
        armé : la palette entière s'y enregistre aussi au scan de sa
        destination, sans preuve de scan, qu'un type désarmé n'exige pas."""
        self.putaway_type.wms_scan_required = False
        picking = self._putaway()
        screen, package = self._read_pallet(picking)
        self._read(screen, self.bin.barcode)
        line = picking.move_line_ids
        self.assertEqual(self._scanned_lines(picking), line, screen.message)
        self.assertEqual(
            (line.qty_picked, line.location_dest_id, line.result_package_id),
            (50, self.bin, package),
        )
        self.assertFalse(line.wms_scan_location_dest_id)
        self._assert_ready_for_the_next_pallet(screen)

    # ------------------------------------------------------------------
    # Un refus de l'enregistrement
    # ------------------------------------------------------------------
    def test_a_refused_save_at_scan_is_shown_and_heard_as_save_refused(self):
        """L'enregistrement au scan refusé par une garde de la confirmation
        (ici, la source de l'écran n'a pas le stock de la palette) : rien
        n'est pris, l'écran montre et sonne ce qu'« Enregistrer » montre et
        sonne, sur le même écran."""
        picking = self._putaway()
        screen, _package = self._read_pallet(picking)
        screen.location_id = self.other_bin
        with self._record_sounds() as at_scan:
            self._read(screen, self.bin.barcode)
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertEqual(screen.message_type, "more_match", screen.message)
        refused = (screen.message_type, screen.message, at_scan)
        with self._record_sounds() as at_save:
            self.assertFalse(screen.action_confirm())
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertEqual((screen.message_type, screen.message, at_save), refused)
        self.assertEqual(at_scan, ["ko"], "le refus seul, sans la cloche du scan")

    # ------------------------------------------------------------------
    # La destination où la palette est déjà
    # ------------------------------------------------------------------
    def test_the_pallet_own_location_scanned_as_destination_is_refused(self):
        """La palette lue en A1, le code de A1 scanné à l'étape de la
        destination : refusé, rien n'est enregistré, la destination reste
        celle d'avant, l'écran reste à l'étape de la destination, une seule
        erreur ; la vraie destination scannée ensuite enregistre."""
        self.shelf.barcode = "LOC-PUT-A1-555"
        picking = self._putaway()
        screen, package = self._read_pallet(picking)
        self.assertEqual(package.location_id, self.shelf)
        destination, step = screen.location_dest_id, screen.step
        with self._record_sounds() as sounds:
            self._read(screen, self.shelf.barcode)
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertEqual(screen.message_type, "more_match", screen.message)
        self.assertIn(
            "%s is where the pallet already is: scan the destination location."
            % self.shelf.display_name,
            screen.message,
        )
        self.assertEqual(
            (
                screen.location_dest_id,
                screen.wms_scanned_location_dest_id,
                screen.step,
                screen.package_id,
            ),
            (destination, self.env["stock.location"], step, package),
        )
        self.assertEqual(sounds, ["ko"])
        self._read(screen, self.bin.barcode)
        self.assertEqual(
            self._scanned_lines(picking).wms_scan_location_dest_id,
            self.bin,
            screen.message,
        )

    def test_the_line_own_location_scanned_as_destination_is_refused(self):
        """Sans palette à l'écran (l'article lu sur une ligne prise en
        partie), l'emplacement de la ligne est celui d'où l'on prend : son
        code scanné comme destination est refusé de même."""
        self.shelf.barcode = "LOC-PUT-A1-555"
        picking = self._planned(30)
        screen = self._screen(picking)
        screen.location_id = self.shelf
        screen.action_product_scaned_post(self.product_a)
        screen.product_qty = 30
        screen.step = self._destination_step(screen)
        self._read(screen, self.shelf.barcode)
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertIn("is where the pallet already is", screen.message)
        self.assertNotEqual(screen.location_dest_id, self.shelf)
        self.assertFalse(screen.wms_scanned_location_dest_id)

    def test_a_transit_source_scanned_as_destination_is_refused(self):
        """La ligne prise d'un emplacement de transit : ce même emplacement
        scanné comme destination est refusé, comme un emplacement interne."""
        transit = self.env["stock.location"].create(
            {
                "name": "Transit 555",
                "usage": "transit",
                "location_id": self.stock.location_id.id,
                "barcode": "LOC-TRANSIT-555",
            }
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.putaway_type.id,
                "location_id": transit.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product_a.id,
                            "product_uom_qty": 30,
                            "uom_id": self.product_a.uom_id.id,
                            "location_id": transit.id,
                            "location_dest_id": self.stock.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        screen = self._screen(picking)
        screen.location_id = transit
        screen.action_product_scaned_post(self.product_a)
        screen.product_qty = 30
        screen.step = self._destination_step(screen)
        self._read(screen, transit.barcode)
        self.assertFalse(self._scanned_lines(picking), screen.message)
        self.assertIn(
            "%s is where the pallet already is" % transit.display_name, screen.message
        )
        self.assertNotEqual(screen.location_dest_id, transit)
        self.assertFalse(screen.wms_scanned_location_dest_id)

    def _destination_step(self, screen):
        return screen.option_group_id.option_ids.filtered(
            lambda option: option.field_name == "location_dest_id"
        )[:1].step

    # ------------------------------------------------------------------
    # La destination au-delà de sa capacité
    # ------------------------------------------------------------------
    def test_a_destination_over_its_capacity_awaits_save(self):
        """La destination ne tient pas la palette (poids) : l'avertissement de
        ``wms_scan_suggestion`` s'affiche et la ligne attend « Enregistrer »,
        qui la prend, le dépassement restant possible (décision du 11 octobre
        2026)."""
        screen_class = type(self.env["wiz.stock.barcodes.read.picking"])
        if not hasattr(screen_class, "_wms_destination_warning"):
            self.skipTest("wms_scan_suggestion n'est pas installé")
        self.product_a.weight = 10
        self.bin.storage_category_id = self.env["stock.storage.category"].create(
            {"name": "Capacité 555", "max_weight": 1}
        )
        picking = self._putaway()
        screen, package = self._read_pallet(picking)
        self._read(screen, self.bin.barcode)
        self._assert_awaits_save(picking, screen, self.bin)
        self.assertIn("cannot hold", screen.message)
        self.assertEqual(screen.wms_scanned_location_dest_id, self.bin)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            (
                self._scanned_lines(picking).location_dest_id,
                self._scanned_lines(picking).wms_scan_location_dest_id,
            ),
            (self.bin, self.bin),
        )

    def test_the_same_destination_scanned_again_after_a_refusal_awaits_save(self):
        picking = self._putaway()
        screen, _package = self._read_pallet(picking)
        screen.location_id = self.other_bin
        self._read(screen, self.bin.barcode)
        self.assertFalse(self._scanned_lines(picking), screen.message)
        screen.location_id = self.shelf
        self._read(screen, self.bin.barcode)
        self._assert_awaits_save(picking, screen, self.bin)
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(self._scanned_lines(picking).wms_scan_location_dest_id, self.bin)
