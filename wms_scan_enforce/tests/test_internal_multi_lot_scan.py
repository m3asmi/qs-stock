# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Ligne 134 de la liste du client — une palette à deux lots sur l'écran de transfert
interne.

Le transfert correctif d'une palette (et la réorganisation) passe par l'écran
de scan du type interne, groupe d'options « INT » de ``stock_barcodes`` : le
lot y est exigé avec la palette, mais il ne se scanne pas. ``stock_barcodes``
ne le pose que pour une palette d'un seul lot : celle qui en porte deux
restait sur l'étape de la palette, et la destination scannée était refusée
« introuvable » (sonde du 2 novembre 2026 sur la démo du client). Ces tests rejouent
le geste du magasinier : scanner la palette, puis la destination, confirmer,
valider.
"""

from datetime import date

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestInternalMultiLotScan(OutboundRequestCase):
    """Palette à deux lots déplacée entière par l'écran de transfert interne."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_int = cls.env.ref("stock.picking_type_internal")
        cls.picking_type_int.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier 134",
                "login": "magasinier.134",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            cls.env.ref("stock.group_stock_multi_locations").id,
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        cls.shelf.barcode = "LOC-134-SRC"
        cls.dest = cls.env["stock.location"].create(
            {
                "name": "Allée B1 134",
                "usage": "internal",
                "location_id": cls.stock.id,
                "barcode": "LOC-134-DEST",
            }
        )
        cls.product_multi = cls._make_product("Article Deux Lots 134", "PM-134")
        cls.product_multi.tracking = "lot"
        cls.lot_a, cls.lot_b = cls.env["stock.lot"].create(
            [
                {"name": name, "product_id": cls.product_multi.id}
                for name in ("LOT-134-A", "LOT-134-B")
            ]
        )
        cls.package = cls.env["stock.package"].create({"name": "PACK-134-PML"})
        cls.env["stock.quant"].create(
            [
                {
                    "product_id": cls.product_multi.id,
                    "location_id": cls.shelf.id,
                    "quantity": 20,
                    "package_id": cls.package.id,
                    "lot_id": lot.id,
                    "owner_id": cls.alpha.id,
                }
                for lot in (cls.lot_a, cls.lot_b)
            ]
        )
        pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.alpha.id,
                "product_id": cls.product_multi.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": 40,
                "dimension_id": cls.dimension.id,
                "package_id": cls.package.id,
                "lot_line_ids": [
                    Command.create(
                        {
                            "carton_qty": 20,
                            "expiry_date": date(2027, 5, 1),
                            "lot_id": lot.id,
                        }
                    )
                    for lot in (cls.lot_a, cls.lot_b)
                ],
            }
        )
        pallet.state = "stored"

    def _new_transfer(self):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_int.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.dest.id,
                "owner_id": self.alpha.id,
            }
        )

    def _internal_transfer(self):
        """Le transfert d'une palette tel que le transfert correctif le pose
        (``wms_zone_derogation._wms_fill_corrective_pallet``) : l'outil d'Odoo
        met la palette entière, une ligne réservée par lot, la palette en
        source et en destination ; la demande se lit sur les lignes."""
        picking = self._new_transfer()
        picking.action_add_entire_packs(self.package.ids)
        for move in picking.move_ids:
            move.product_uom_qty = sum(move.move_line_ids.mapped("quantity"))
        picking.action_confirm()
        return picking

    def _transfer_of_lines(self, lines):
        """Un transfert dont chaque ligne réserve ``(quant, quantité)``."""
        picking = self._new_transfer()
        move = self.env["stock.move"].create(
            {
                "product_id": self.product_multi.id,
                "product_uom_qty": sum(qty for _quant, qty in lines),
                "uom_id": self.product_multi.uom_id.id,
                "location_id": self.shelf.id,
                "location_dest_id": self.dest.id,
                "picking_id": picking.id,
            }
        )
        self.env["stock.move.line"].create(
            [
                {
                    "move_id": move.id,
                    "picking_id": picking.id,
                    "product_id": quant.product_id.id,
                    "uom_id": quant.product_id.uom_id.id,
                    "quantity": qty,
                    "location_id": quant.location_id.id,
                    "location_dest_id": self.dest.id,
                    "lot_id": quant.lot_id.id,
                    "package_id": quant.package_id.id,
                    "owner_id": quant.owner_id.id,
                }
                for quant, qty in lines
            ]
        )
        picking.action_confirm()
        return picking

    def _screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _read(self, screen, code):
        screen._barcode_scanned = code
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _save_at_destination(self, screen, picking):
        """Scanner la destination de la palette entière : ce scan l'enregistre
        (décision du 12 novembre 2026), et l'écran attend la suivante."""
        package = screen.package_id
        self._read(screen, self.dest.barcode)
        saved = picking.move_line_ids.filtered(
            lambda line: line.package_id == package and line.barcode_scanned
        )
        self.assertTrue(saved, screen.message)
        self.assertEqual(saved.location_dest_id, self.dest)
        self.assertFalse(screen.package_id, "l'écran attend la palette suivante")

    def test_two_lot_pallet_moves_whole_by_pallet_then_destination(self):
        """Palette, puis destination, confirmer : chaque lot part sur sa ligne,
        et la palette arrive entière à sa destination."""
        picking = self._internal_transfer()
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self.assertEqual(screen.package_id, self.package, screen.message)
        self.assertEqual(screen.product_qty, 40, "la palette entière est proposée")
        reserved = picking.move_line_ids
        self._save_at_destination(screen, picking)
        self.assertEqual(picking.move_line_ids, reserved, "les lignes réservées servent")
        self.assertEqual(
            sorted(
                (
                    line.lot_id.name,
                    line.package_id,
                    line.result_package_id,
                    line.location_dest_id,
                    line.qty_picked,
                )
                for line in picking.move_line_ids
            ),
            [
                ("LOT-134-A", self.package, self.package, self.dest, 20),
                ("LOT-134-B", self.package, self.package, self.dest, 20),
            ],
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            sorted(
                (quant.lot_id.name, quant.location_id, quant.package_id, quant.quantity)
                for quant in self.package.quant_ids.filtered("quantity")
            ),
            [
                ("LOT-134-A", self.dest, self.package, 20),
                ("LOT-134-B", self.dest, self.package, 20),
            ],
        )

    def test_a_two_lot_pallet_after_a_one_lot_pallet_keeps_its_lines(self):
        """Une palette d'un lot confirmée d'abord sur le même écran : la palette
        à deux lots qui suit reprend ses propres lignes réservées, et c'est elle
        qui arrive entière (relecture du 2 novembre 2026)."""
        lot_c = self.env["stock.lot"].create(
            {"name": "LOT-134-C", "product_id": self.product_multi.id}
        )
        one_lot = self.env["stock.package"].create({"name": "PACK-134-P1"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product_multi.id,
                "location_id": self.shelf.id,
                "quantity": 15,
                "package_id": one_lot.id,
                "lot_id": lot_c.id,
                "owner_id": self.alpha.id,
            }
        )
        picking = self._new_transfer()
        picking.action_add_entire_packs((one_lot | self.package).ids)
        for move in picking.move_ids:
            move.product_uom_qty = sum(move.move_line_ids.mapped("quantity"))
        picking.action_confirm()
        reserved = picking.move_line_ids
        screen = self._screen(picking)
        for package in (one_lot, self.package):
            self._read(screen, package.name)
            self.assertEqual(screen.package_id, package, screen.message)
            self._save_at_destination(screen, picking)
        self.assertEqual(picking.move_line_ids, reserved, "les lignes réservées servent")
        self.assertEqual(
            sorted(
                (line.lot_id.name, line.package_id, line.result_package_id, line.qty_picked)
                for line in picking.move_line_ids
            ),
            [
                ("LOT-134-A", self.package, self.package, 20),
                ("LOT-134-B", self.package, self.package, 20),
                ("LOT-134-C", one_lot, one_lot, 15),
            ],
        )

    def test_a_lot_partly_reserved_on_the_pallet_is_not_taken_whole(self):
        """10 cartons du lot A réservés sur la palette, 10 autres en vrac : la
        palette n'est pas prise entière, ses 20 cartons de A sortiraient hors
        de la réservation (relecture du 2 novembre 2026)."""
        loose_a = self.env["stock.quant"].create(
            {
                "product_id": self.product_multi.id,
                "location_id": self.shelf.id,
                "quantity": 10,
                "lot_id": self.lot_a.id,
                "owner_id": self.alpha.id,
            }
        )
        on_pallet = self.package.quant_ids
        picking = self._transfer_of_lines(
            [
                (on_pallet.filtered(lambda quant: quant.lot_id == self.lot_a), 10),
                (on_pallet.filtered(lambda quant: quant.lot_id == self.lot_b), 20),
                (loose_a, 10),
            ]
        )
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self.assertEqual(screen.package_id, self.package, screen.message)
        self.assertFalse(screen._wms_whole_pallet_lot_quants())
        self.assertNotEqual(screen.product_qty, 40, "la palette n'est pas proposée")

    def test_a_pallet_off_the_guided_line_is_not_taken_whole(self):
        """Une réorganisation, deux palettes du même article, un mouvement par
        palette (``wms_reorg_plan``) : la palette scannée hors de la ligne
        guidée ne se prend pas entière, l'écran ne traite que le mouvement de
        cette ligne ; celle de la ligne guidée, oui (relecture du 2 novembre
        2026, décision du pilote)."""
        lot_c, lot_d = self.env["stock.lot"].create(
            [
                {"name": name, "product_id": self.product_multi.id}
                for name in ("LOT-134-C", "LOT-134-D")
            ]
        )
        second = self.env["stock.package"].create({"name": "PACK-134-PML2"})
        self.env["stock.quant"].create(
            [
                {
                    "product_id": self.product_multi.id,
                    "location_id": self.shelf.id,
                    "quantity": 10,
                    "package_id": second.id,
                    "lot_id": lot.id,
                    "owner_id": self.alpha.id,
                }
                for lot in (lot_c, lot_d)
            ]
        )
        picking = self._new_transfer()
        for package in (self.package, second):
            quants = package.quant_ids
            self.env["stock.move"].create(
                {
                    "picking_id": picking.id,
                    "product_id": self.product_multi.id,
                    "uom_id": self.product_multi.uom_id.id,
                    "product_uom_qty": sum(quants.mapped("quantity")),
                    "location_id": self.shelf.id,
                    "location_dest_id": self.dest.id,
                    "move_line_ids": [
                        Command.create(
                            {
                                "picking_id": picking.id,
                                "quant_id": quant.id,
                                "quantity": quant.quantity,
                                "location_dest_id": self.dest.id,
                                "result_package_id": package.id,
                            }
                        )
                        for quant in quants
                    ],
                }
            )
        picking.action_confirm()
        screen = self._screen(picking)
        guided = screen.todo_line_id.stock_move_ids.move_line_ids.package_id
        self.assertEqual(len(guided), 1, "la ligne guidée porte une palette")
        off = (self.package | second) - guided
        self._read(screen, off.name)
        self.assertEqual(screen.package_id, off, screen.message)
        self.assertFalse(screen._wms_whole_pallet_lot_quants())
        self.assertNotEqual(
            screen.product_qty,
            sum(off.quant_ids.mapped("quantity")),
            "la palette hors de la ligne guidée n'est pas proposée",
        )

    def test_a_destination_chosen_after_the_scan_is_kept(self):
        """Sans verrou, le scan de la palette la pose comme destination, comme
        ``stock_barcodes`` pour une palette d'un lot, et l'écran l'affiche ; un
        autre colis choisi ensuite à la main la reconditionne : ses lots se
        prennent un à un (relecture du 2 novembre 2026, décision du pilote)."""
        picking = self._internal_transfer()
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self.assertEqual(screen.package_id, self.package, screen.message)
        self.assertEqual(screen.result_package_id, self.package)
        self.assertTrue(screen._wms_whole_pallet_lot_quants())
        screen.result_package_id = self.env["stock.package"].create(
            {"name": "PACK-134-CHOISI"}
        )
        self.assertFalse(screen._wms_whole_pallet_lot_quants())

    def test_a_partial_take_does_not_make_the_pallet_its_destination(self):
        """10 cartons du lot A pris sur une palette de 20 A et 20 B : la palette
        ne part pas entière, son colis ne devient pas la destination de la
        ligne prise, qui l'aurait mis à deux emplacements (relecture du
        2 novembre 2026, décision du pilote)."""
        on_pallet = self.package.quant_ids
        picking = self._transfer_of_lines(
            [(on_pallet.filtered(lambda quant: quant.lot_id == self.lot_a), 10)]
        )
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self.assertEqual(screen.package_id, self.package, screen.message)
        self.assertFalse(screen._wms_whole_pallet_lot_quants())
        self.assertNotEqual(screen.result_package_id, self.package)

    def test_a_pallet_taken_whole_is_not_the_destination_of_the_next(self):
        """Palette A prise entière, puis palette B prise en partie sur le même
        écran : la destination de B n'est pas A, ses cartons n'iraient pas dans
        le colis de A sans que l'opérateur l'ait choisi (relecture du
        2 novembre 2026, décision du pilote)."""
        lot_c, lot_d = self.env["stock.lot"].create(
            [
                {"name": name, "product_id": self.product_multi.id}
                for name in ("LOT-134-C", "LOT-134-D")
            ]
        )
        second = self.env["stock.package"].create({"name": "PACK-134-PML2"})
        quant_c, _quant_d = self.env["stock.quant"].create(
            [
                {
                    "product_id": self.product_multi.id,
                    "location_id": self.shelf.id,
                    "quantity": 10,
                    "package_id": second.id,
                    "lot_id": lot.id,
                    "owner_id": self.alpha.id,
                }
                for lot in (lot_c, lot_d)
            ]
        )
        picking = self._new_transfer()
        picking.action_add_entire_packs(self.package.ids)
        for move in picking.move_ids:
            move.product_uom_qty = sum(move.move_line_ids.mapped("quantity"))
        self.env["stock.move"].create(
            {
                "picking_id": picking.id,
                "product_id": self.product_multi.id,
                "uom_id": self.product_multi.uom_id.id,
                "product_uom_qty": 5,
                "location_id": self.shelf.id,
                "location_dest_id": self.dest.id,
                "move_line_ids": [
                    Command.create(
                        {
                            "picking_id": picking.id,
                            "quant_id": quant_c.id,
                            "quantity": 5,
                            "location_dest_id": self.dest.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self.assertEqual(screen.product_qty, 40, "la palette A part entière")
        self._save_at_destination(screen, picking)
        self._read(screen, second.name)
        self.assertEqual(screen.package_id, second, screen.message)
        self.assertFalse(screen._wms_whole_pallet_lot_quants())
        self.assertNotEqual(screen.result_package_id, self.package)

    def test_another_locked_destination_package_takes_the_pallet_lot_by_lot(self):
        """L'opérateur verrouille un autre colis de destination : il
        reconditionne, la palette ne part pas entière dans son colis ; ses lots
        se prennent un à un (relecture du 2 novembre 2026, décision du pilote)."""
        picking = self._internal_transfer()
        screen = self._screen(picking)
        screen.result_package_id = self.env["stock.package"].create(
            {"name": "PACK-134-AUTRE"}
        )
        screen.keep_result_package = True
        self._read(screen, self.package.name)
        self.assertEqual(screen.package_id, self.package, screen.message)
        self.assertFalse(screen._wms_whole_pallet_lot_quants())
        self.assertNotEqual(screen.product_qty, 40, "la palette n'est pas proposée")

    def test_a_pallet_reserved_on_one_move_per_lot_is_not_taken_whole(self):
        """Un transfert fait à la main, un mouvement par lot : l'écran guidé ne
        prend qu'un mouvement à la fois, la palette n'y est pas prise entière
        (relecture du 2 novembre 2026, décision du pilote)."""
        picking = self._new_transfer()
        for quant in self.package.quant_ids:
            move = self.env["stock.move"].create(
                {
                    "product_id": self.product_multi.id,
                    "product_uom_qty": quant.quantity,
                    "uom_id": self.product_multi.uom_id.id,
                    "location_id": self.shelf.id,
                    "location_dest_id": self.dest.id,
                    "picking_id": picking.id,
                }
            )
            self.env["stock.move.line"].create(
                {
                    "move_id": move.id,
                    "picking_id": picking.id,
                    "product_id": self.product_multi.id,
                    "uom_id": self.product_multi.uom_id.id,
                    "quantity": quant.quantity,
                    "location_id": self.shelf.id,
                    "location_dest_id": self.dest.id,
                    "lot_id": quant.lot_id.id,
                    "package_id": self.package.id,
                    "result_package_id": self.package.id,
                    "owner_id": self.alpha.id,
                }
            )
        picking.action_confirm()
        self.assertEqual(len(picking.move_ids), 2)
        screen = self._screen(picking)
        self._read(screen, self.package.name)
        self.assertEqual(screen.package_id, self.package, screen.message)
        self.assertFalse(screen._wms_whole_pallet_lot_quants())
        self.assertNotEqual(screen.product_qty, 40, "la palette n'est pas proposée")
