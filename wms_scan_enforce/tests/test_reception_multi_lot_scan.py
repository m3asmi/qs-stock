# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Plusieurs lots d'un même article à la réception rangée.

Un listing pose un mouvement par (article, lot) annoncé
(``wms_reception_listing``). Au scan, chaque lot se compte sur le mouvement
qui l'annonce, et ce mouvement quitte la liste des attentes ; ``stock_barcodes``
rattachait toute ligne nouvelle au premier mouvement de l'article (recette MKZ
du 25 octobre 2026 : 23 cartons sur une demande de 10, les deux autres lots
restés à 0).
"""

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

RECEPTION_PUTAWAY_GROUP = (
    "wms_scan_enforce.stock_barcodes_option_group_reception_putaway"
)
LOT_CARTONS = (("ML-LOT-10", 10), ("ML-LOT-08", 8), ("ML-LOT-05", 5))


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestReceptionMultiLotScan(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Cariste réception multi-lots",
                "login": "cariste.reception.multilots",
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
        cls.product_a.write({"tracking": "lot", "barcode": "EAN-ML-PA-001"})
        cls.bin = cls.env["stock.location"].create(
            {
                "name": "Alvéole M1",
                "usage": "internal",
                "location_id": cls.stock.id,
                "barcode": "LOC-ML-M1",
            }
        )
        cls.reception_type = cls.env["stock.picking.type"].create(
            {
                "name": "Réception rangée multi-lots",
                "code": "incoming",
                "sequence_code": "RECML",
                "warehouse_id": cls.stock.warehouse_id.id,
                "default_location_src_id": cls.supplier_loc.id,
                "default_location_dest_id": cls.stock.id,
                "barcode_option_group_id": cls.env.ref(RECEPTION_PUTAWAY_GROUP).id,
                "wms_scan_required": True,
            }
        )
        cls.lots = cls.env["stock.lot"].create(
            [
                {"name": name, "product_id": cls.product_a.id}
                for name, _qty in LOT_CARTONS
            ]
        )

    def _reception(self):
        """Une réception comme la pose un listing : un mouvement par lot
        annoncé, chacun de sa demande, et une palette vide par lot."""
        vals = {
            "picking_type_id": self.reception_type.id,
            "location_id": self.supplier_loc.id,
            "location_dest_id": self.stock.id,
            "move_ids": [
                Command.create(
                    {
                        "product_id": self.product_a.id,
                        "wms_announced_lot_id": lot.id,
                        "product_uom_qty": qty,
                        "uom_id": self.product_a.uom_id.id,
                        "location_id": self.supplier_loc.id,
                        "location_dest_id": self.stock.id,
                    }
                )
                for lot, (_name, qty) in zip(self.lots, LOT_CARTONS)
            ],
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 1000
        picking = self.env["stock.picking"].create(vals)
        picking.action_confirm()
        self.assertEqual(len(picking.move_ids), 3, "un mouvement par lot annoncé")
        pallets = self.env["stock.package"].create(
            [{"name": "PAL-ML-%s" % name} for name, _qty in LOT_CARTONS]
        )
        return picking, pallets

    def _read(self, screen, barcode):
        """Lire un code, comme le fait le client web."""
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _scan_lot(self, picking, pallet, lot, qty):
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        barcodes = (pallet.name, self.product_a.barcode, lot.name, self.bin.barcode)
        for barcode in barcodes:
            self._read(screen, barcode)
        self.assertEqual(
            (screen.result_package_id, screen.lot_id, screen.location_dest_id),
            (pallet, lot, self.bin),
            screen.message,
        )
        screen.product_qty = qty
        self.assertTrue(screen.action_confirm(), screen.message)
        return screen

    def test_each_lot_is_counted_on_its_announced_move(self):
        picking, pallets = self._reception()
        screen = False
        for lot, pallet, (_name, qty) in zip(self.lots, pallets, LOT_CARTONS):
            screen = self._scan_lot(picking, pallet, lot, qty)
        for lot, (_name, qty) in zip(self.lots, LOT_CARTONS):
            move = picking.move_ids.filtered(
                lambda move, lot=lot: move.wms_announced_lot_id == lot
            )
            self.assertEqual(move.qty_picked, qty, lot.name)
            self.assertEqual(move.move_line_ids.filtered("qty_picked").lot_id, lot)
        self.assertFalse(
            screen.pending_move_ids.filtered(
                lambda todo: todo.product_id == self.product_a
            ),
            "chaque lot scanné quitte la liste des attentes",
        )

    def test_lot_reuses_the_line_of_its_announced_move_on_a_shared_pallet(self):
        """Lignes déjà posées sur une même palette multi-lots : le lot scanné
        en premier, qui n'est pas celui du premier mouvement, se compte sur la
        ligne de son mouvement."""
        picking, pallets = self._reception()
        shared = pallets[0]
        lines = picking.move_ids.move_line_ids
        self.assertEqual(len(lines.move_id), 3, "une ligne en attente par mouvement")
        lines.write({"result_package_id": shared.id})
        second_lot, qty = self.lots[1], LOT_CARTONS[1][1]
        self._scan_lot(picking, shared, second_lot, qty)
        move = picking.move_ids.filtered(
            lambda move: move.wms_announced_lot_id == second_lot
        )
        self.assertEqual(move.qty_picked, qty)
        self.assertEqual(move.move_line_ids.filtered("qty_picked").lot_id, second_lot)
        first = picking.move_ids.filtered(
            lambda move: move.wms_announced_lot_id == self.lots[0]
        )
        self.assertFalse(first.move_line_ids.filtered("qty_picked"))

    def test_lot_skips_another_lot_line_already_at_the_scanned_bin(self):
        """Seule la ligne d'un autre lot annoncé vise déjà l'alvéole scannée :
        le lot scanné ne s'y compte pas, il va sur son propre mouvement."""
        picking, pallets = self._reception()
        first_lot, second_lot = self.lots[0], self.lots[1]
        moves = {move.wms_announced_lot_id: move for move in picking.move_ids}
        moves[second_lot].move_line_ids.write({"location_dest_id": self.bin.id})
        self._scan_lot(picking, pallets[0], first_lot, 10)
        self.assertEqual(moves[first_lot].qty_picked, 10)
        self.assertEqual(
            moves[first_lot].move_line_ids.filtered("qty_picked").lot_id, first_lot
        )
        self.assertFalse(moves[second_lot].move_line_ids.filtered("qty_picked"))

    def test_surplus_of_a_lot_stays_on_its_announced_move(self):
        """12 cartons du lot annoncé pour 10, lignes sur une même palette : le
        surplus reste sur le mouvement de ce lot, pas sur celui d'un autre."""
        picking, pallets = self._reception()
        shared = pallets[0]
        picking.move_ids.move_line_ids.write({"result_package_id": shared.id})
        first_lot = self.lots[0]
        self._scan_lot(picking, shared, first_lot, 12)
        first = picking.move_ids.filtered(
            lambda move: move.wms_announced_lot_id == first_lot
        )
        self.assertEqual(first.qty_picked, 12)
        others = picking.move_ids - first
        self.assertFalse(others.move_line_ids.filtered("qty_picked"))

    def test_scanned_pallets_fill_the_pending_line(self):
        """Recette MKZ W.1 (05/11/2026) : entre les scans et la validation, la
        réception affichait 160 pour une demande de 80 ; la ligne en attente
        restait à côté des lignes scannées. Deux palettes d'un même lot
        remplissent la demande sans la dépasser."""
        picking, pallets = self._reception()
        lot, qty = self.lots[0], LOT_CARTONS[0][1]
        move = picking.move_ids.filtered(
            lambda move: move.wms_announced_lot_id == lot
        )
        self.assertEqual(sum(move.move_line_ids.mapped("quantity")), qty)
        self._scan_lot(picking, pallets[0], lot, 6)
        self._scan_lot(picking, pallets[1], lot, 4)
        self.assertEqual(move.qty_picked, qty)
        self.assertEqual(
            sum(move.move_line_ids.mapped("quantity")),
            qty,
            "les scans remplissent la ligne en attente, sans s'y ajouter",
        )
