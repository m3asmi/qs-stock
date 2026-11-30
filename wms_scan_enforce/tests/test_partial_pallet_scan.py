# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Tâche 105 — une palette entamée au scan de sortie garde son reste.

Scanner une palette sur l'écran de sortie la posait à la fois comme colis
source et comme colis de destination. Le magasinier qui n'en prenait qu'une
partie (20 cartons sur 40) déplaçait alors ces cartons « dans la palette » :
à la validation, Odoo 20 trouvait le même colis à deux endroits et refusait
le transfert. Ces tests rejouent le geste du magasinier sur l'écran de scan —
scanner la palette, saisir les cartons pris, confirmer — puis valident la
sortie. Une palette que la sortie prend entière est comptée dès son scan,
sans saisie ni « Enregistrer » (décision de Rachid du 2 novembre 2026) :
chaque test dit lequel des deux gestes il attend.

Le décor vient de ``wms_outbound_request`` : des palettes rangées dans une
allée, chacune son colis et son quant.
"""

from datetime import date
from unittest.mock import patch

from lxml import etree

from odoo.fields import Command
from odoo.tests import Form, tagged
from odoo.tools.safe_eval import safe_eval

from odoo.addons.stock_barcodes.wizard.stock_barcodes_read_picking import (
    WizStockBarcodesReadPicking as StockBarcodesReadPicking,
)
from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestPartialPalletScan(OutboundRequestCase):
    """Entamée, la palette garde son reste ; entière, elle part en colis."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # L'écran de sortie tel que l'installation de wms_scan_enforce le pose.
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier 105",
                "login": "magasinier.105",
                "group_ids": [
                    Command.set(
                        [
                            cls.env.ref("stock.group_stock_user").id,
                            # Sans l'option « Colis », l'écran ne lit pas le
                            # code d'une palette.
                            cls.env.ref("stock.group_tracking_lot").id,
                            cls.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        cls.product_lot = cls._make_product("Article Lot 105", "PL-105")
        cls.product_lot.tracking = "lot"
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-105", "product_id": cls.product_lot.id}
        )
        cls.pallet_40 = cls._make_owned_pallet(cls.product_lot, 40, "P40", lot=cls.lot)
        cls.product_plain = cls._make_product("Article Sans Lot 105", "PS-105")
        cls.pallet_30 = cls._make_owned_pallet(cls.product_plain, 30, "P30")
        # Une palette qui porte deux lots d'un même article, 20 cartons chacun.
        cls.product_multi = cls._make_product("Article Deux Lots 105", "PM-105")
        cls.product_multi.tracking = "lot"
        cls.lot_a, cls.lot_b = cls.env["stock.lot"].create(
            [
                {"name": name, "product_id": cls.product_multi.id}
                for name in ("LOT-105-A", "LOT-105-B")
            ]
        )
        cls.pallet_multi = cls._make_multi_lot_pallet(
            cls.product_multi, [(cls.lot_a, 20), (cls.lot_b, 20)], "PML"
        )

    @classmethod
    def _make_multi_lot_pallet(cls, product, lots_cartons, name):
        """Une palette d'Alpha qui porte plusieurs lots d'un même article."""
        package = cls.env["stock.package"].create({"name": "PACK-105-%s" % name})
        cls.env["stock.quant"].create(
            [
                {
                    "product_id": product.id,
                    "location_id": cls.shelf.id,
                    "quantity": cartons,
                    "package_id": package.id,
                    "lot_id": lot.id,
                    "owner_id": cls.alpha.id,
                }
                for lot, cartons in lots_cartons
            ]
        )
        pallet = cls.env["wms.pallet"].create(
            {
                "owner_id": cls.alpha.id,
                "product_id": product.id,
                "sanitary_category_id": cls.category.id,
                "carton_qty": sum(cartons for _lot, cartons in lots_cartons),
                "dimension_id": cls.dimension.id,
                "package_id": package.id,
                "lot_line_ids": [
                    Command.create(
                        {
                            "carton_qty": cartons,
                            "expiry_date": date(2027, 5, 1),
                            "lot_id": lot.id,
                        }
                    )
                    for lot, cartons in lots_cartons
                ],
            }
        )
        pallet.state = "stored"
        return pallet

    @classmethod
    def _make_owned_pallet(cls, product, cartons, name, lot=None):
        """Une palette d'Alpha, dont le quant porte aussi la propriété native."""
        pallet = cls._make_pallet(
            product,
            cartons,
            owner=cls.alpha,
            expiry_date=date(2027, 5, 1),
            lot=lot,
            name=name,
        )
        pallet.package_id.quant_ids.owner_id = cls.alpha
        return pallet

    # ------------------------------------------------------------------
    # Le geste du magasinier
    # ------------------------------------------------------------------
    def _outgoing_picking(self, demands):
        """Une sortie réservée ; ``demands`` : [(article, cartons), …]."""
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
                            "product_id": product.id,
                            "product_uom_qty": cartons,
                            "uom_id": product.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                    for product, cartons in demands
                ],
            }
        )
        picking.action_confirm()
        picking.action_assign()
        return picking

    def _scan_screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _scan(self, screen, pallet, code=None):
        """Scanner le code de la palette, comme le fait le client web : le nom
        de son colis, ou ``code``."""
        screen._barcode_scanned = code or pallet.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, pallet.package_id, screen.message)

    def _take(self, screen, pallet, cartons, lot=None):
        """Une palette entamée : la scanner, choisir le lot s'il le faut,
        saisir les cartons pris, confirmer. Son scan ne la compte pas."""
        self._scan(screen, pallet)
        self.assertFalse(screen.product_qty, "une palette entamée n'est pas proposée")
        if lot:
            screen.lot_id = lot
        screen.product_qty = cartons
        self.assertTrue(screen.action_confirm(), screen.message)

    def _scan_whole(self, screen, pallet, leaves=True, code=None):
        """Une palette que la sortie prend entière : son scan la compte toute,
        sans saisie ni « Enregistrer », et l'écran la laisse (décision de
        Rachid du 2 novembre 2026). Un écran qui garde ses valeurs garde
        aussi la palette (``leaves=False``), comme après « Enregistrer ».
        ``code`` : le code lu, le nom du colis par défaut."""
        package = pallet.package_id
        cartons = sum(
            quant.quantity
            for quant in package.quant_ids
            if quant.quantity > 0 and quant.location_id.usage == "internal"
        )
        screen._barcode_scanned = code or package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        counted = screen.picking_id.move_line_ids.filtered(
            lambda line: line.package_id == package and line.barcode_scanned
        )
        self.assertEqual(
            sum(counted.mapped("qty_picked")),
            cartons,
            "la palette est comptée au scan",
        )
        if leaves:
            self.assertNotEqual(screen.package_id, package, "l'écran laisse la palette")
        self.assertFalse(screen.product_qty, "aucune quantité ne reste à confirmer")

    def _refused_confirmation(self):
        """Toute confirmation refusée : le scan d'une palette entière la laisse
        proposée sur l'écran, seul état où une proposition dure à la sortie."""

        def refuse(wizard):
            wizard._set_messagge_info("more_match", "Ligne refusée")
            return False

        return patch.object(StockBarcodesReadPicking, "_process_stock_move_line", refuse)

    def _scanned(self, picking):
        """(palette source, colis de destination, cartons) de chaque ligne.

        Une fois les quants déplacés, Odoo 20 repasse ``_check_entire_pack``
        sur la sortie (``stock.move.line._action_done``) et marquerait « colis
        entier » la ligne qui a pris autant qu'il reste — 20 sur 40 — sans rien
        déplacer de plus : la lecture après validation prouve que la marque
        est retirée.
        """
        return picking.move_line_ids.mapped(
            lambda line: (line.package_id, line.result_package_id, line.qty_picked)
        )

    def _pallet_quants(self, pallet):
        """(emplacement, propriétaire, lot, cartons) de chaque quant de la palette."""
        quants = self.env["stock.quant"].search(
            [("package_id", "=", pallet.package_id.id), ("quantity", "!=", 0)]
        )
        return [
            (quant.location_id, quant.owner_id, quant.lot_id, quant.quantity)
            for quant in quants
        ]

    def _assert_rest(self, pallet, cartons):
        """Le reste est dans la palette, à son emplacement, avec lot et propriétaire."""
        self.assertEqual(
            self._pallet_quants(pallet),
            [(self.shelf, self.alpha, pallet.lot_id, cartons)],
        )
        self.assertEqual(pallet.residual_carton_qty, cartons)
        self.assertTrue(pallet.is_open, "la palette est entamée")
        self.assertEqual(pallet.state, "stored")
        self.assertEqual(pallet.location_id, self.shelf)

    # ------------------------------------------------------------------
    # Les cas
    # ------------------------------------------------------------------
    def test_assigned_delivery_scan_counts_only_the_open_delivery(self):
        first = self._outgoing_picking([(self.product_lot, 10)])
        second = self._outgoing_picking([(self.product_lot, 10)])
        (first | second).write({"user_id": self.picker.id})

        screen = self._scan_screen(first)
        self.assertEqual(screen.picking_id, first)
        self._take(screen, self.pallet_40, 7, lot=self.lot)

        self.assertEqual(sum(first.move_line_ids.mapped("qty_picked")), 7)
        self.assertEqual(sum(second.move_line_ids.mapped("qty_picked")), 0)

    def test_partial_pallet_leaves_its_rest_in_the_pallet(self):
        """20 cartons sur 40 : la sortie se valide, 20 restent dans la palette."""
        picking = self._outgoing_picking([(self.product_lot, 20)])
        self._take(self._scan_screen(picking), self.pallet_40, 20)
        self.assertEqual(
            self._scanned(picking),
            [(self.pallet_40.package_id, self.env["stock.package"], 20)],
            "les cartons pris quittent la palette, qui reste la source",
        )
        self.assertEqual(
            (picking.move_line_ids.lot_id, picking.move_line_ids.owner_id),
            (self.lot, self.alpha),
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            self._scanned(picking),
            [(self.pallet_40.package_id, self.env["stock.package"], 20)],
            "la sortie validée n'a pas la palette entamée pour destination",
        )
        self.assertFalse(picking.move_line_ids.is_entire_pack)
        self._assert_rest(self.pallet_40, 20)

    def test_whole_pallet_still_leaves_as_a_package(self):
        """40 cartons sur 40 : la palette, comptée au scan, part entière, en
        colis, comme avant."""
        picking = self._outgoing_picking([(self.product_lot, 40)])
        self._scan_whole(self._scan_screen(picking), self.pallet_40)
        package = self.pallet_40.package_id
        self.assertEqual(self._scanned(picking), [(package, package, 40)])
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(self._scanned(picking), [(package, package, 40)])
        self.assertEqual(
            self._pallet_quants(self.pallet_40),
            [(self.customer_loc, self.alpha, self.lot, 40)],
        )
        self.assertEqual(self.pallet_40.residual_carton_qty, 0)

    def test_two_partial_pallets_in_one_picking(self):
        """Deux palettes entamées dans une même sortie : chacune garde son reste."""
        picking = self._outgoing_picking(
            [(self.product_lot, 20), (self.product_plain, 10)]
        )
        screen = self._scan_screen(picking)
        self._take(screen, self.pallet_40, 20)
        self._take(screen, self.pallet_30, 10)
        no_package = self.env["stock.package"]
        self.assertEqual(
            set(self._scanned(picking)),
            {
                (self.pallet_40.package_id, no_package, 20),
                (self.pallet_30.package_id, no_package, 10),
            },
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self._assert_rest(self.pallet_40, 20)
        self._assert_rest(self.pallet_30, 20)

    def test_scan_check_counts_a_partial_pallet_as_scanned(self):
        """Le scan bloquant compte la palette entamée comme scannée.

        Une palette entamée et une palette entière partent dans la même
        sortie, validée sans autre confirmation que leur scan.
        """
        self.assertTrue(self.picking_type_out.wms_scan_required)
        picking = self._outgoing_picking(
            [(self.product_lot, 20), (self.product_plain, 30)]
        )
        screen = self._scan_screen(picking)
        self._take(screen, self.pallet_40, 20)
        self._scan_whole(screen, self.pallet_30)
        package_30 = self.pallet_30.package_id
        self.assertEqual(
            set(self._scanned(picking)),
            {
                (self.pallet_40.package_id, self.env["stock.package"], 20),
                (package_30, package_30, 30),
            },
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self._assert_rest(self.pallet_40, 20)
        self.assertEqual(
            self._pallet_quants(self.pallet_30),
            [(self.customer_loc, self.alpha, self.env["stock.lot"], 30)],
        )

    def test_one_lot_of_a_two_lot_pallet_leaves_the_other_in_it(self):
        """Tout le lot réservé d'une palette à deux lots : l'autre lot y reste."""
        picking = self._outgoing_picking([(self.product_multi, 20)])
        reserved = picking.move_line_ids.lot_id
        self.assertEqual(len(reserved), 1)
        self._take(self._scan_screen(picking), self.pallet_multi, 20, lot=reserved)
        package = self.pallet_multi.package_id
        self.assertEqual(
            self._scanned(picking), [(package, self.env["stock.package"], 20)]
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            self._pallet_quants(self.pallet_multi),
            [(self.shelf, self.alpha, (self.lot_a | self.lot_b) - reserved, 20)],
        )
        self.assertEqual(self.pallet_multi.residual_carton_qty, 20)

    def test_an_empty_shipping_package_keeps_its_cartons(self):
        """Un colis d'expédition créé à l'écran reste la destination choisie."""
        picking = self._outgoing_picking([(self.product_plain, 10)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_30)
        screen.action_create_package()
        shipping = screen.result_package_id
        self.assertTrue(shipping)
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            self._scanned(picking), [(self.pallet_30.package_id, shipping, 10)]
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            self.env["stock.quant"]
            .search([("package_id", "=", shipping.id)])
            .mapped(lambda quant: (quant.location_id, quant.quantity)),
            [(self.customer_loc, 10)],
        )
        self._assert_rest(self.pallet_30, 20)

    def test_two_shipping_packages_from_one_pallet_stay_apart(self):
        """Dix cartons d'une palette dans un colis, dix dans un autre : la seconde
        confirmation ne reprend pas la ligne du premier colis."""
        picking = self._outgoing_picking([(self.product_plain, 20)])
        screen = self._scan_screen(picking)
        shippings = self.env["stock.package"]
        for _box in range(2):
            self._scan(screen, self.pallet_30)
            screen.action_create_package()
            shippings |= screen.result_package_id
            screen.product_qty = 10
            self.assertTrue(screen.action_confirm(), screen.message)
        package = self.pallet_30.package_id
        self.assertEqual(
            set(self._scanned(picking)) - {(package, self.env["stock.package"], 0)},
            {(package, shippings[0], 10), (package, shippings[1], 10)},
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        for shipping in shippings:
            self.assertEqual(
                self.env["stock.quant"]
                .search([("package_id", "=", shipping.id)])
                .mapped(lambda quant: (quant.location_id, quant.quantity)),
                [(self.customer_loc, 10)],
            )
        self._assert_rest(self.pallet_30, 10)

    def test_a_pallet_partly_repacked_is_not_its_destination(self):
        """Un lot d'une palette à deux lots mis dans un colis d'expédition, l'autre
        pris sans colis : la palette n'est la destination d'aucune ligne. La
        sortie n'en demande qu'une partie (30 sur 40) : la palette est entamée,
        chaque lot se saisit ; entière, son scan la prendrait toute. Chez MKZ,
        une palette sortie entière part entière, sans être défaite lot par lot
        dans un colis (réponse de Rachid du 2 novembre 2026)."""
        picking = self._outgoing_picking([(self.product_multi, 30)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_multi)
        self.assertFalse(screen.product_qty)
        screen.lot_id = self.lot_a
        screen.action_create_package()
        shipping = screen.result_package_id
        screen.product_qty = 20
        self.assertTrue(screen.action_confirm(), screen.message)
        self._scan(screen, self.pallet_multi)
        screen.result_package_id = False
        screen.lot_id = self.lot_b
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        package = self.pallet_multi.package_id
        self.assertEqual(
            sorted(
                (line.lot_id.name, line.package_id, line.result_package_id, line.quantity)
                for line in picking.move_line_ids
                if line.quantity
            ),
            [
                ("LOT-105-A", package, shipping, 20),
                ("LOT-105-B", package, self.env["stock.package"], 10),
            ],
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(self.pallet_multi.residual_carton_qty, 10)

    def test_a_locked_stored_pallet_does_not_take_cartons(self):
        """Une palette stockée verrouillée en destination : les cartons pris en
        partie d'une autre palette n'y entrent pas."""
        picking = self._outgoing_picking([(self.product_plain, 10)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_30)
        screen.result_package_id = self.pallet_40.package_id
        screen.action_keep_result_package()
        self.assertTrue(screen.keep_result_package)
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            self._scanned(picking),
            [(self.pallet_30.package_id, self.env["stock.package"], 10)],
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self._assert_rest(self.pallet_30, 20)
        self.assertEqual(
            self._pallet_quants(self.pallet_40),
            [(self.shelf, self.alpha, self.lot, 40)],
        )

    def test_a_locked_shipping_package_stays_the_destination(self):
        """Un colis d'expédition vide verrouillé reste la destination d'une
        confirmation à l'autre."""
        picking = self._outgoing_picking([(self.product_plain, 20)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_30)
        screen.action_create_package()
        shipping = screen.result_package_id
        screen.action_keep_result_package()
        for _round in range(2):
            self._scan(screen, self.pallet_30)
            self.assertEqual(screen.result_package_id, shipping)
            screen.product_qty = 10
            self.assertTrue(screen.action_confirm(), screen.message)
            self.assertEqual(screen.result_package_id, shipping)
        package = self.pallet_30.package_id
        self.assertEqual(
            sum(
                line.quantity
                for line in picking.move_line_ids
                if (line.package_id, line.result_package_id) == (package, shipping)
            ),
            20,
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            self.env["stock.quant"]
            .search([("package_id", "=", shipping.id)])
            .mapped(lambda quant: (quant.location_id, quant.quantity)),
            [(self.customer_loc, 20)],
        )
        self._assert_rest(self.pallet_30, 10)

    def test_a_whole_pallet_destination_does_not_carry_over(self):
        """Une palette entière confirmée, puis une palette à deux lots entamée :
        les cartons de la seconde ne partent pas dans la première."""
        picking = self._outgoing_picking(
            [(self.product_plain, 30), (self.product_multi, 20)]
        )
        reserved = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_multi
        ).lot_id
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_30)
        self._take(screen, self.pallet_multi, 20, lot=reserved)
        package_30 = self.pallet_30.package_id
        package_multi = self.pallet_multi.package_id
        self.assertEqual(
            set(self._scanned(picking)),
            {
                (package_30, package_30, 30),
                (package_multi, self.env["stock.package"], 20),
            },
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            self._pallet_quants(self.pallet_30),
            [(self.customer_loc, self.alpha, self.env["stock.lot"], 30)],
        )
        self.assertEqual(
            self._pallet_quants(self.pallet_multi),
            [(self.shelf, self.alpha, (self.lot_a | self.lot_b) - reserved, 20)],
        )

    def test_a_two_lot_pallet_leaves_whole_on_one_scan(self):
        """Recette MKZ C.3 : la palette à deux lots, scannée une fois, part
        entière, en colis ; aucun lot à choisir, chaque lot garde sa ligne
        réservée. Son scan la compte (décision de Rachid du 2 novembre 2026) :
        la prendre lot par lot, en deux confirmations, n'est plus un geste."""
        picking = self._outgoing_picking([(self.product_multi, 40)])
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_multi)
        self.assertFalse(screen.lot_id)
        package = self.pallet_multi.package_id
        self.assertEqual(
            sorted(
                (line.lot_id.name, line.package_id, line.result_package_id, line.quantity)
                for line in picking.move_line_ids
                if line.quantity
            ),
            [
                ("LOT-105-A", package, package, 20),
                ("LOT-105-B", package, package, 20),
            ],
        )
        self.assertTrue(
            all(picking.move_line_ids.filtered("quantity").mapped("barcode_scanned"))
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            set(self._pallet_quants(self.pallet_multi)),
            {
                (self.customer_loc, self.alpha, self.lot_a, 20),
                (self.customer_loc, self.alpha, self.lot_b, 20),
            },
        )

    def test_two_two_lot_pallets_each_leave_whole_on_one_scan(self):
        """Écran qui garde ses valeurs : la seconde palette à deux lots part
        aussi entière d'un seul scan."""
        self.picking_type_out.barcode_option_group_id.keep_screen_values = True
        second = self._make_multi_lot_pallet(
            self.product_multi, [(self.lot_a, 20), (self.lot_b, 20)], "PML2"
        )
        picking = self._outgoing_picking([(self.product_multi, 80)])
        screen = self._scan_screen(picking)
        for pallet in (self.pallet_multi, second):
            self._scan_whole(screen, pallet, leaves=False)
            self.assertFalse(screen.lot_id, "aucun lot ne reste sur l'écran")
        self.assertEqual(
            sorted(
                (line.package_id.name, line.lot_id.name, line.quantity)
                for line in picking.move_line_ids
                if line.barcode_scanned
            ),
            [
                ("PACK-105-PML", "LOT-105-A", 20),
                ("PACK-105-PML", "LOT-105-B", 20),
                ("PACK-105-PML2", "LOT-105-A", 20),
                ("PACK-105-PML2", "LOT-105-B", 20),
            ],
        )

    def test_kept_screen_forgets_proposal_after_count_before_new_input(self):
        """A new quantity on retained A cannot be used to count pallet B."""
        self.picking_type_out.barcode_option_group_id.keep_screen_values = True
        second = self._make_multi_lot_pallet(
            self.product_multi, [(self.lot_a, 20), (self.lot_b, 20)], "PML2"
        )
        picking = self._outgoing_picking([(self.product_multi, 80)])
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_multi, leaves=False)
        self.assertEqual(screen.package_id, self.pallet_multi.package_id)
        self.assertFalse(screen.product_qty)
        screen.product_qty = 40
        screen.barcode = second.package_id.name
        self.assertFalse(screen.process_barcode_package_id())
        screen._barcode_scanned = second.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, self.pallet_multi.package_id)
        self.assertEqual(screen.product_qty, 40)
        self.assertEqual(
            sum(picking.move_line_ids.filtered(
                lambda line: line.package_id == self.pallet_multi.package_id
            ).mapped("qty_picked")),
            40,
        )
        self.assertFalse(sum(picking.move_line_ids.filtered(
            lambda line: line.package_id == second.package_id
        ).mapped("qty_picked")))

    def test_a_pallet_already_partly_scanned_is_not_taken_whole_again(self):
        """Un lot de la palette déjà pris : la palette n'est plus entière, le
        lot pris n'est pas compté deux fois. Entière, son scan la compterait
        toute : le lot A est marqué pris sur sa ligne, comme un scan d'avant."""
        picking = self._outgoing_picking([(self.product_multi, 60)])
        taken = picking.move_line_ids.filtered(lambda line: line.lot_id == self.lot_a)
        taken.write({"barcode_scanned": True, "qty_picked": 20})
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_multi)
        self.assertFalse(screen.product_qty, "le reste n'est pas proposé en entier")
        screen.product_qty = 20
        self.assertFalse(screen.action_confirm(), "sans lot, rien n'est pris")
        self.assertEqual(
            sorted(
                (line.lot_id.name, line.quantity)
                for line in picking.move_line_ids
                if line.barcode_scanned
            ),
            [("LOT-105-A", 20)],
        )

    def test_a_whole_pallet_refused_on_one_lot_takes_none(self):
        """Un lot refusé à la confirmation que fait le scan : aucun lot de la
        palette n'est pris, l'écran garde le refus et la palette proposée."""
        picking = self._outgoing_picking([(self.product_multi, 40)])
        screen = self._scan_screen(picking)
        original = StockBarcodesReadPicking._process_stock_move_line
        calls = []

        def refuse_second_lot(wizard):
            calls.append(wizard.lot_id)
            if len(calls) == 2:
                wizard._set_messagge_info("more_match", "Lot refusé")
                return False
            return original(wizard)

        with patch.object(
            StockBarcodesReadPicking, "_process_stock_move_line", refuse_second_lot
        ):
            self._scan(screen, self.pallet_multi)
        self.assertEqual(len(calls), 2)
        self.assertIn("Lot refusé", screen.message)
        self.assertFalse(screen.lot_id)
        self.assertEqual(screen.product_qty, 40)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))

    def test_a_two_lot_pallet_beyond_the_demand_still_asks_its_lot(self):
        """La demande ne prend pas toute la palette : le lot reste à choisir."""
        picking = self._outgoing_picking([(self.product_multi, 20)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_multi)
        self.assertFalse(screen.product_qty)
        screen.product_qty = 20
        self.assertFalse(screen.action_confirm(), "sans lot, rien n'est pris")
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))

    def test_the_lot_of_a_two_lot_pallet_is_chosen_after_its_scan(self):
        """Recette MKZ du 31 octobre 2026 (MKZ/OUT/00008 et 00009) : la sortie
        n'entame qu'un lot d'une palette à deux lots. Le champ du lot restait
        en lecture seule hors saisie manuelle, et le crayon de la carte remplit
        l'écran depuis le mouvement, sans palette : les cartons comptés sur une
        ligne sans palette faisaient refuser la validation. Le lot se choisit
        à l'écran après le scan ; pris de la palette lue, l'autre lot y reste."""
        picking = self._outgoing_picking([(self.product_multi, 5)])
        reserved = picking.move_line_ids.lot_id
        self.assertEqual(len(reserved), 1)
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_multi)
        self.assertFalse(screen.lot_id)
        self.assertFalse(screen.manual_entry)
        self.assertEqual(
            screen.message, f"{self.pallet_multi.package_id.name} (Enter Lot)"
        )
        form = Form(screen)
        form.lot_id = reserved
        form.product_qty = 5
        form.save()
        self.assertTrue(screen.action_confirm(), screen.message)
        package = self.pallet_multi.package_id
        self.assertEqual(
            self._scanned(picking), [(package, self.env["stock.package"], 5)]
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertCountEqual(
            self._pallet_quants(self.pallet_multi),
            [
                (self.shelf, self.alpha, reserved, 15),
                (self.shelf, self.alpha, (self.lot_a | self.lot_b) - reserved, 20),
            ],
        )

    def test_only_the_lots_of_the_read_pallet_are_offered(self):
        """Le champ du lot ne s'ouvre qu'une palette lue, à la sortie, et ne
        propose que les lots qu'elle porte ; ailleurs, il reste tel qu'il était."""
        arch = etree.fromstring(
            self.env.ref(
                "stock_barcodes.view_stock_barcodes_read_picking_form"
            ).get_combined_arch()
        )
        (field,) = arch.xpath("//group[@name='scan_fields']//field[@name='lot_id']")
        elsewhere = self.env["stock.lot"].create(
            {"name": "LOT-394-AILLEURS", "product_id": self.product_multi.id}
        )
        self._make_owned_pallet(self.product_multi, 10, "P394", lot=elsewhere)
        read = {
            "manual_entry": False,
            "picking_type_code": "outgoing",
            "product_id": self.product_multi.id,
            "package_id": self.pallet_multi.package_id.id,
        }
        lots = self.env["stock.lot"]
        self.assertFalse(safe_eval(field.get("readonly"), read))
        self.assertEqual(
            lots.search(safe_eval(field.get("domain"), read)), self.lot_a | self.lot_b
        )
        for values in (
            dict(read, package_id=False),
            dict(read, picking_type_code="internal"),
        ):
            self.assertTrue(safe_eval(field.get("readonly"), values), values)
            self.assertIn(elsewhere, lots.search(safe_eval(field.get("domain"), values)))
        manual = dict(read, manual_entry=True, package_id=False)
        self.assertFalse(safe_eval(field.get("readonly"), manual))

    def test_an_internal_transfer_does_not_ask_for_the_closed_lot(self):
        """Relecture du 31 octobre 2026 : seul l'écran de sortie ouvre le champ
        du lot sur une palette lue ; celui d'un transfert interne, qui le garde
        fermé, n'invite pas à le saisir."""
        internal = self.env.ref("stock.picking_type_internal")
        internal.barcode_option_group_id = self.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_internal"
        )
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": internal.id,
                "location_id": self.stock.id,
                "location_dest_id": self.stock.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product_multi.id,
                            "product_uom_qty": 5,
                            "uom_id": self.product_multi.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.stock.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        screen = self._scan_screen(picking)
        screen.update(
            {
                "location_id": self.shelf.id,
                "package_id": self.pallet_multi.package_id.id,
                "product_id": self.product_multi.id,
                "lot_id": False,
            }
        )
        screen.action_show_step()
        self.assertEqual(screen.step, 2)
        self.assertEqual(screen.message, "Scan Palette")

    def test_a_pallet_with_an_unreserved_lot_is_not_taken_whole(self):
        """Rejeu MKZ du 25 octobre 2026 : la palette porte un lot que le bon ne
        réserve pas sur elle ; elle ne part pas entière, le lot réservé se
        prend seul, et la palette suivante de la réservation reste prise."""
        lot_x, lot_y = self.env["stock.lot"].create(
            [
                {"name": name, "product_id": self.product_multi.id}
                for name in ("LOT-338-X", "LOT-338-Y")
            ]
        )
        mixed = self._make_multi_lot_pallet(
            self.product_multi, [(lot_x, 10), (lot_y, 30)], "P338"
        )
        other = self._make_multi_lot_pallet(self.product_multi, [(lot_y, 30)], "Q338")
        # La demande impose le lot Y : 30 sur chaque palette, rien du lot X.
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
                            "product_id": self.product_multi.id,
                            "product_uom_qty": 60,
                            "uom_id": self.product_multi.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        # La confirmation réserve d'elle-même, sans le lot imposé.
        picking.do_unreserve()
        move = picking.move_ids
        for pallet in (mixed, other):
            move._update_reserved_quantity(
                30,
                self.shelf,
                lot_id=lot_y,
                package_id=pallet.package_id,
                owner_id=self.alpha,
            )
        move._recompute_state()
        self.assertEqual(
            sorted(
                (line.package_id.name, line.lot_id.name, line.quantity)
                for line in picking.move_line_ids
            ),
            [("PACK-105-P338", "LOT-338-Y", 30), ("PACK-105-Q338", "LOT-338-Y", 30)],
        )
        screen = self._scan_screen(picking)
        self._scan(screen, mixed)
        self.assertFalse(screen.product_qty, "la palette n'est pas proposée entière")
        screen.lot_id = lot_y
        screen.product_qty = 30
        self.assertTrue(screen.action_confirm(), screen.message)
        # La palette suivante, d'un lot, tient entière dans ce qui reste.
        self._scan_whole(screen, other)
        self.assertEqual(
            sorted(
                (line.package_id.name, line.lot_id.name, line.quantity)
                for line in picking.move_line_ids
                if line.barcode_scanned
            ),
            [("PACK-105-P338", "LOT-338-Y", 30), ("PACK-105-Q338", "LOT-338-Y", 30)],
        )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(
            self._pallet_quants(mixed), [(self.shelf, self.alpha, lot_x, 10)]
        )

    # ------------------------------------------------------------------
    # La palette d'un lot, ou sans lot, que la sortie prend entière
    # (rejeu MKZ du 29 octobre 2026, MKZ/OUT/00005, PAL-00008)
    # ------------------------------------------------------------------
    def test_a_one_lot_pallet_taken_whole_is_counted_at_its_scan(self):
        """La palette réservée entière : son scan la compte, son lot sur sa
        ligne, sans saisie ni « Enregistrer » (décision de Rachid du
        2 novembre 2026)."""
        picking = self._outgoing_picking([(self.product_lot, 40)])
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_40)
        package = self.pallet_40.package_id
        self.assertEqual(self._scanned(picking), [(package, package, 40)])
        self.assertEqual(picking.move_line_ids.lot_id, self.lot)
        self.assertTrue(picking.move_line_ids.barcode_scanned)

    def test_a_partial_pallet_is_not_counted_at_its_scan(self):
        """20 cartons sur 40 : le scan ne compte rien et ne propose rien, la
        quantité se saisit (décision de Rachid du 2 novembre 2026)."""
        picking = self._outgoing_picking([(self.product_lot, 20)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_40)
        self.assertFalse(screen.product_qty)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        self.assertEqual(screen.package_id, self.pallet_40.package_id)

    def test_an_untracked_pallet_taken_whole_is_counted_at_its_scan(self):
        picking = self._outgoing_picking([(self.product_plain, 30)])
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_30)
        package = self.pallet_30.package_id
        self.assertEqual(self._scanned(picking), [(package, package, 30)])

    def test_a_pallet_reserved_whole_beside_loose_cartons_is_counted(self):
        """40 cartons : la palette de 30 réservée entière, et 10 en vrac. La
        palette tient dans ce qui reste à prendre : le vrac réservé à côté
        n'empêche pas son compte au scan (relecture du 30 octobre 2026)."""
        self.env["stock.quant"].create(
            {
                "product_id": self.product_plain.id,
                "location_id": self.shelf.id,
                "quantity": 10,
                "owner_id": self.alpha.id,
            }
        )
        picking = self._outgoing_picking([(self.product_plain, 40)])
        picking.do_unreserve()
        move = picking.move_ids
        for cartons, package in ((30, self.pallet_30.package_id), (10, None)):
            move._update_reserved_quantity(
                cartons, self.shelf, package_id=package, owner_id=self.alpha
            )
        move._recompute_state()
        self.assertEqual(
            sorted(
                (bool(line.package_id), line.quantity)
                for line in picking.move_line_ids
            ),
            [(False, 10), (True, 30)],
        )
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_30)
        package = self.pallet_30.package_id
        # Le vrac reste à prendre : sa ligne garde sa réservation, rien de pris.
        empty = self.env["stock.package"]
        self.assertCountEqual(
            self._scanned(picking), [(package, package, 30), (empty, empty, 0)]
        )

    def test_two_pallets_one_partly_reserved_are_not_proposed(self):
        """70 cartons sur deux palettes de 40 : l'une est entamée par la
        réservation : aucune n'est proposée."""
        second = self._make_owned_pallet(self.product_lot, 40, "P40B", lot=self.lot)
        picking = self._outgoing_picking([(self.product_lot, 70)])
        self.assertEqual(
            sorted(picking.move_line_ids.mapped("quantity")), [30, 40]
        )
        for pallet in (self.pallet_40, second):
            screen = self._scan_screen(picking)
            self._scan(screen, pallet)
            self.assertFalse(screen.product_qty, pallet.package_id.name)

    def test_a_pallet_beside_a_partly_reserved_two_lot_pallet_is_not_proposed(self):
        """80 cartons : une palette d'un lot réservée entière, et le lot X seul
        d'une palette à deux lots. Cette palette est entamée par la réservation :
        rien n'est proposé, pas même pour l'autre (spec D2)."""
        lot_x, lot_y = self.env["stock.lot"].create(
            [
                {"name": name, "product_id": self.product_multi.id}
                for name in ("LOT-384-X", "LOT-384-Y")
            ]
        )
        single = self._make_multi_lot_pallet(
            self.product_multi, [(self.lot_a, 40)], "S384"
        )
        mixed = self._make_multi_lot_pallet(
            self.product_multi, [(lot_x, 40), (lot_y, 40)], "M384"
        )
        picking = self._outgoing_picking([(self.product_multi, 80)])
        picking.do_unreserve()
        move = picking.move_ids
        for pallet, lot in ((single, self.lot_a), (mixed, lot_x)):
            move._update_reserved_quantity(
                40,
                self.shelf,
                lot_id=lot,
                package_id=pallet.package_id,
                owner_id=self.alpha,
            )
        move._recompute_state()
        self.assertEqual(
            sorted(
                (line.package_id.name, line.lot_id.name, line.quantity)
                for line in picking.move_line_ids
            ),
            [("PACK-105-M384", "LOT-384-X", 40), ("PACK-105-S384", "LOT-105-A", 40)],
        )
        screen = self._scan_screen(picking)
        self._scan(screen, single)
        self.assertFalse(screen.product_qty)

    def test_a_pallet_beyond_the_demand_is_not_proposed(self):
        picking = self._outgoing_picking([(self.product_lot, 20)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_40)
        self.assertFalse(screen.product_qty)

    def test_a_pallet_already_scanned_is_not_proposed_again(self):
        picking = self._outgoing_picking([(self.product_lot, 40)])
        # 20 cartons déjà pris sur sa ligne, comme un scan d'avant : entière,
        # la palette serait comptée toute à son premier scan.
        picking.move_line_ids.write({"barcode_scanned": True, "qty_picked": 20})
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_40)
        self.assertFalse(screen.product_qty, "la palette entamée n'est plus entière")

    def test_an_unreserved_pallet_is_not_proposed(self):
        """Une autre palette que la réservée : rien n'est proposé, le motif du
        changement reste demandé."""
        spare = self._make_owned_pallet(self.product_plain, 30, "P30B")
        picking = self._outgoing_picking([(self.product_plain, 30)])
        reserved = picking.move_line_ids.package_id
        other = spare if reserved == self.pallet_30.package_id else self.pallet_30
        self.assertNotEqual(other.package_id, reserved)
        screen = self._scan_screen(picking)
        self._scan(screen, other)
        self.assertFalse(screen.product_qty)

    def _reserved_and_spare(self):
        """Une sortie de 30 : la palette qu'elle réserve, et une autre."""
        spare = self._make_owned_pallet(self.product_plain, 30, "P30B")
        picking = self._outgoing_picking([(self.product_plain, 30)])
        if picking.move_line_ids.package_id == self.pallet_30.package_id:
            return picking, self.pallet_30, spare
        return picking, spare, self.pallet_30

    def test_a_proposal_does_not_outlive_its_pallet(self):
        """La palette réservée proposée, puis une autre scannée, ou la palette
        vidée : la quantité proposée ne passe pas à ce que l'écran montre
        ensuite (relecture du 29 octobre 2026)."""
        picking, reserved, other = self._reserved_and_spare()
        screen = self._scan_screen(picking)
        with self._refused_confirmation():
            self._scan(screen, reserved)
            self.assertEqual(screen.product_qty, 30)
            self._scan(screen, other)
            self.assertFalse(screen.product_qty, "l'autre palette n'a pas de proposition")
            self._scan(screen, reserved)
            self.assertEqual(screen.product_qty, 30)
            screen.action_clean_package()
            self.assertFalse(screen.product_qty, "la palette vidée emporte la sienne")

    def test_a_pallet_typed_by_hand_drops_the_proposal(self):
        """En saisie manuelle, l'autre palette tapée : la proposition de la
        palette scannée avant ne passe pas à celle-ci."""
        picking, reserved, other = self._reserved_and_spare()
        screen = self._scan_screen(picking)
        with self._refused_confirmation():
            self._scan(screen, reserved)
            self.assertEqual(screen.product_qty, 30)
            screen.manual_entry = True
            form = Form(screen)
            form.package_id = other.package_id
            self.assertFalse(form.product_qty)

    def test_a_typed_quantity_stays_when_the_pallet_changes(self):
        """Un autre scan ne remplace pas une quantité saisie et non comptée."""
        other = self._make_owned_pallet(self.product_plain, 30, "P30B")
        picking = self._outgoing_picking([(self.product_plain, 20)])
        reserved = (
            self.pallet_30
            if picking.move_line_ids.package_id == self.pallet_30.package_id
            else other
        )
        other = other if reserved == self.pallet_30 else self.pallet_30
        screen = self._scan_screen(picking)
        self._scan(screen, reserved)
        screen.product_qty = 12
        screen._barcode_scanned = other.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, reserved.package_id)
        self.assertEqual(screen.product_qty, 12)
        self.assertFalse(sum(picking.move_line_ids.mapped("qty_picked")))
        screen.action_clean_values()
        self.assertFalse(screen.product_qty)
        self._scan(screen, other)
        self.assertFalse(screen.product_qty)

    def test_clear_forgets_proposal_before_equal_typed_quantity(self):
        """A quantity typed after Clear is not an old pallet's proposal."""
        whole_product = self._make_product("Article entier 605", "WE-605")
        whole = self._make_owned_pallet(whole_product, 12, "WE12")
        picking = self._outgoing_picking([
            (whole_product, 12), (self.product_plain, 20),
        ])
        spare = self._make_owned_pallet(self.product_plain, 30, "P30B")
        part = self.pallet_30
        self.assertEqual(
            picking.move_line_ids.filtered(
                lambda line: line.package_id == part.package_id
            ).quantity,
            20,
        )
        screen = self._scan_screen(picking)
        with self._refused_confirmation():
            self._scan(screen, whole)
        self.assertEqual(screen.product_qty, 12)
        screen.action_clean_values()
        self.assertFalse(screen.product_qty)
        self._scan(screen, part)
        self.assertFalse(screen.product_qty)
        screen.product_qty = 12
        screen.barcode = spare.package_id.name
        self.assertFalse(screen.process_barcode_package_id())
        screen._barcode_scanned = spare.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, part.package_id)
        self.assertEqual(screen.product_qty, 12)
        self.assertFalse(sum(picking.move_line_ids.mapped("qty_picked")))

    def test_package_trash_forgets_old_proposal_after_typed_quantity(self):
        """Clearing A's package must not mark B's equal input as a proposal."""
        whole_product = self._make_product("Article entier 605", "WE-605")
        whole = self._make_owned_pallet(whole_product, 12, "WE12")
        picking = self._outgoing_picking([
            (whole_product, 12), (self.product_plain, 20),
        ])
        spare = self._make_owned_pallet(self.product_plain, 30, "P30B")
        screen = self._scan_screen(picking)
        with self._refused_confirmation():
            self._scan(screen, whole)
        self.assertEqual(screen.product_qty, 12)
        screen.product_qty = 6
        screen.action_clean_package()
        self.assertFalse(screen.package_id)
        self.assertEqual(screen.product_qty, 6)
        self._scan(screen, self.pallet_30)
        screen.product_qty = 12
        screen.barcode = spare.package_id.name
        self.assertFalse(screen.process_barcode_package_id())
        self.assertEqual(screen.package_id, self.pallet_30.package_id)
        self.assertEqual(screen.product_qty, 12)
        self.assertFalse(sum(picking.move_line_ids.mapped("qty_picked")))

    def test_new_whole_pallet_keeps_equal_fresh_proposal_after_trash(self):
        """A fresh proposal of the same number belongs to the new pallet."""
        first_product = self._make_product("Article entier A 605", "WEA-605")
        next_product = self._make_product("Article entier B 605", "WEB-605")
        first = self._make_owned_pallet(first_product, 12, "WEA12")
        next_pallet = self._make_owned_pallet(next_product, 12, "WEB12")
        picking = self._outgoing_picking([
            (first_product, 12), (next_product, 12),
        ])
        screen = self._scan_screen(picking)
        with self._refused_confirmation():
            self._scan(screen, first)
            self.assertEqual(screen.product_qty, 12)
            screen.product_qty = 6
            screen.action_clean_package()
            self._scan(screen, next_pallet)
        self.assertEqual(screen.package_id, next_pallet.package_id)
        self.assertEqual(screen.product_qty, 12)
        self.assertEqual(screen.wms_proposed_qty, 12)
        self.assertFalse(sum(picking.move_line_ids.mapped("qty_picked")))

    def test_typed_multi_lot_quantity_and_lot_survive_another_scan(self):
        """The unconfirmed lot and quantity belong to the scanned pallet."""
        picking = self._outgoing_picking([(self.product_multi, 10)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_multi)
        screen.lot_id = self.lot_a
        screen.product_qty = 6
        screen._barcode_scanned = self.pallet_40.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, self.pallet_multi.package_id)
        self.assertEqual(screen.lot_id, self.lot_a)
        self.assertEqual(screen.product_qty, 6)
        self.assertFalse(sum(picking.move_line_ids.mapped("qty_picked")))

    def test_duplicate_package_name_cannot_hide_another_pallet(self):
        """A name shared by A and B cannot silently replace A's draft."""
        other = self._make_owned_pallet(self.product_plain, 30, "P30B")
        picking = self._outgoing_picking([(self.product_plain, 20)])
        reserved = (
            self.pallet_30
            if picking.move_line_ids.package_id == self.pallet_30.package_id
            else other
        )
        other = other if reserved == self.pallet_30 else self.pallet_30
        screen = self._scan_screen(picking)
        self._scan(screen, reserved)
        screen.product_qty = 12
        other.package_id.name = reserved.package_id.name
        screen.barcode = reserved.package_id.name
        self.assertFalse(screen.process_barcode_package_id())
        self.assertIn("Confirm or clear", screen.message)
        screen._barcode_scanned = reserved.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, reserved.package_id)
        self.assertEqual(screen.product_qty, 12)
        self.assertIn("Clear", screen.message)
        self.assertFalse(sum(picking.move_line_ids.mapped("qty_picked")))
        self.assertNotEqual(reserved.barcode, reserved.package_id.name)
        screen.barcode = reserved.barcode
        self.assertTrue(screen.process_barcode_package_id(), screen.message)
        self.assertEqual(screen.package_id, reserved.package_id)
        self.assertEqual(screen.product_qty, 12)
        self.assertFalse(sum(picking.move_line_ids.mapped("qty_picked")))

    def test_a_proposal_does_not_outlive_its_lot(self):
        """La palette du lot LOT-105 proposée, puis son lot vidé, ou un autre
        lot choisi à la main : la palette n'a rien de ce lot, rien n'est
        proposé (relecture du 30 octobre 2026)."""
        other_lot = self.env["stock.lot"].create(
            {"name": "LOT-105-AUTRE", "product_id": self.product_lot.id}
        )
        picking = self._outgoing_picking([(self.product_lot, 40)])
        screen = self._scan_screen(picking)
        with self._refused_confirmation():
            self._scan(screen, self.pallet_40)
            self.assertEqual(screen.product_qty, 40)
            screen.action_clean_lot()
            self.assertFalse(screen.product_qty, "le lot vidé emporte la proposition")
            self._scan(screen, self.pallet_40)
            self.assertEqual(screen.product_qty, 40)
            screen.manual_entry = True
            form = Form(screen)
            form.lot_id = other_lot
            self.assertFalse(form.product_qty, "l'autre lot n'a pas de proposition")

    def test_a_pallet_reserved_elsewhere_is_not_proposed(self):
        """Une autre sortie a réservé 10 cartons de la palette : elle n'est
        plus entière à prendre, et son scan n'en propose aucune quantité."""
        other = self._outgoing_picking([(self.product_plain, 10)])
        self.assertEqual(other.move_line_ids.package_id, self.pallet_30.package_id)
        picking = self._outgoing_picking([(self.product_plain, 20)])
        self.assertEqual(
            picking.move_line_ids.package_id, self.pallet_30.package_id
        )
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_30)
        self.assertFalse(screen.product_qty)
        self.assertEqual(other.move_line_ids.quantity, 10, "l'autre garde sa part")

    def test_a_two_lot_pallet_reserved_elsewhere_is_not_taken_whole(self):
        """Une autre sortie a réservé 10 cartons de la palette à deux lots : la
        sortie qui réserve le reste, sur ses deux lots, ne la prend pas entière
        à son scan, et l'autre garde sa part."""
        other = self._outgoing_picking([(self.product_multi, 10)])
        self.assertEqual(other.move_line_ids.package_id, self.pallet_multi.package_id)
        picking = self._outgoing_picking([(self.product_multi, 40)])
        self.assertEqual(picking.move_line_ids.lot_id, self.lot_a | self.lot_b)
        self.assertEqual(sum(picking.move_line_ids.mapped("quantity")), 30)
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_multi)
        self.assertFalse(screen.product_qty, "la palette n'est pas proposée entière")
        self.assertEqual(sum(other.move_line_ids.mapped("quantity")), 10)

    def test_without_manual_confirmation_nothing_is_proposed(self):
        """Une proposition ne prend jamais seule : un écran qui confirme au scan
        ne reçoit pas de quantité."""
        self.picking_type_out.barcode_option_group_id.is_manual_confirm = False
        picking = self._outgoing_picking([(self.product_lot, 40)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_40)
        self.assertFalse(screen.product_qty)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))

    def test_without_manual_confirmation_a_two_lot_pallet_is_not_proposed(self):
        """La palette à deux lots non plus : son scan la prenait toute
        (relecture du 30 octobre 2026)."""
        self.picking_type_out.barcode_option_group_id.is_manual_confirm = False
        picking = self._outgoing_picking([(self.product_multi, 40)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_multi)
        self.assertFalse(screen.product_qty)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))

    def test_only_the_outgoing_screen_changes(self):
        """Réception, transfert interne : le scan pose toujours la palette en destination."""
        package = self.pallet_40.package_id
        option_group = self.picking_type_out.barcode_option_group_id
        expected = {
            "outgoing": self.env["stock.package"],
            "internal": package,
            "incoming": package,
        }
        for code, destination in expected.items():
            with self.subTest(code=code):
                screen = (
                    self.env["wiz.stock.barcodes.read.picking"]
                    .with_user(self.picker)
                    .create(
                        {
                            "option_group_id": option_group.id,
                            "picking_type_code": code,
                            "step": 1,
                            "location_id": self.shelf.id,
                        }
                    )
                )
                self._scan(screen, self.pallet_40)
                self.assertEqual(screen.result_package_id, destination)

    # ------------------------------------------------------------------
    # Le code-barres de la palette (tâche 444)
    # ------------------------------------------------------------------
    def _barcode_of(self, pallet):
        """Le code-barres de la palette, qui ne nomme aucun colis."""
        code = pallet.barcode
        self.assertTrue(code)
        self.assertFalse(
            self.env["stock.package"].search_count([("name", "=", code)]),
            "le code-barres de la palette n'est pas le nom d'un colis",
        )
        return code

    def test_a_whole_pallet_is_read_by_its_barcode(self):
        """Le code-barres de la palette, autre que le nom de son colis, la lit :
        prise entière, elle est comptée à son scan."""
        picking = self._outgoing_picking([(self.product_plain, 30)])
        self._scan_whole(
            self._scan_screen(picking),
            self.pallet_30,
            code=self._barcode_of(self.pallet_30),
        )
        self.assertEqual(
            picking.move_line_ids.filtered("barcode_scanned").package_id,
            self.pallet_30.package_id,
        )

    def test_a_partial_pallet_is_read_by_its_barcode(self):
        """Lue par son code-barres, une palette entamée suit les mêmes règles :
        elle attend ses cartons, puis garde son reste."""
        picking = self._outgoing_picking([(self.product_lot, 20)])
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_40, code=self._barcode_of(self.pallet_40))
        self.assertFalse(screen.product_qty, "une palette entamée n'est pas proposée")
        screen.product_qty = 20
        self.assertTrue(screen.action_confirm(), screen.message)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self._assert_rest(self.pallet_40, 20)

    def test_a_renamed_package_is_read_by_its_pallet_barcode(self):
        """Le colis renommé après la création de la palette : le code-barres de
        la palette, figé, la lit encore."""
        code = self.pallet_30.barcode
        self.pallet_30.package_id.name = "COLIS-RENOMME-444"
        picking = self._outgoing_picking([(self.product_plain, 30)])
        self._scan_whole(
            self._scan_screen(picking),
            self.pallet_30,
            code=self._barcode_of(self.pallet_30),
        )
        self.assertEqual(self.pallet_30.barcode, code)

    def test_a_pallet_barcode_never_takes_a_namesake_package(self):
        """Un autre colis, avec du stock, porte le même nom que celui de la
        palette : son code-barres ne prend ni ce colis ni ses cartons."""
        package = self.pallet_30.package_id
        package.name = "COLIS-444-DOUBLE"
        picking = self._outgoing_picking([(self.product_plain, 30)])
        # Créé après la réservation : la sortie ne réserve que la palette.
        namesake = self.env["stock.package"].create({"name": "COLIS-444-DOUBLE"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product_plain.id,
                "location_id": self.shelf.id,
                "quantity": 5,
                "package_id": namesake.id,
                "owner_id": self.alpha.id,
            }
        )
        screen = self._scan_screen(picking)
        # Prise entière, la palette est comptée à son scan, et l'écran la laisse.
        self._scan_whole(screen, self.pallet_30, code=self.pallet_30.barcode)
        self.assertFalse(
            picking.move_line_ids.filtered(
                lambda line: line.package_id == namesake and line.qty_picked
            )
        )

    def test_a_failed_pallet_barcode_read_writes_no_scan_proof(self):
        """La palette lue par son code-barres n'a de stock qu'hors de l'entrepôt,
        un colis du même nom en a : la lecture échoue, et aucune preuve de scan
        n'est écrite pour le colis déjà sur l'écran (décision du lead du 4
        novembre)."""
        package = self.pallet_30.package_id
        package.name = "COLIS-444-DEHORS"
        picking = self._outgoing_picking([(self.product_lot, 40)])
        package.quant_ids.sudo().write({"location_id": self.customer_loc.id})
        namesake = self.env["stock.package"].create({"name": "COLIS-444-DEHORS"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product_plain.id,
                "location_id": self.shelf.id,
                "quantity": 5,
                "package_id": namesake.id,
                "owner_id": self.alpha.id,
            }
        )
        screen = self._scan_screen(picking)
        screen.package_id = self.pallet_40.package_id
        self.assertFalse(screen.wms_scanned_package_id)
        screen._barcode_scanned = self.pallet_30.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertFalse(screen.wms_scanned_package_id, screen.message)
        self.assertNotEqual(screen.package_id, namesake)

    def test_a_failed_read_of_the_shown_pallet_writes_no_scan_proof(self):
        """Le colis de la palette est déjà sur l'écran, sans stock lisible, et un
        colis du même nom en a : son code-barres n'écrit aucune preuve de scan
        (décision du lead du 4 novembre, avant la mise en service MKZ)."""
        package = self.pallet_30.package_id
        package.name = "COLIS-444-AFFICHE"
        picking = self._outgoing_picking([(self.product_lot, 40)])
        package.quant_ids.sudo().write({"location_id": self.customer_loc.id})
        namesake = self.env["stock.package"].create({"name": "COLIS-444-AFFICHE"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product_plain.id,
                "location_id": self.shelf.id,
                "quantity": 5,
                "package_id": namesake.id,
                "owner_id": self.alpha.id,
            }
        )
        screen = self._scan_screen(picking)
        screen.package_id = package
        self.assertFalse(screen.wms_scanned_package_id)
        screen._barcode_scanned = self.pallet_30.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertFalse(screen.wms_scanned_package_id, screen.message)

    def test_an_unknown_code_reads_no_pallet(self):
        """Un code qui n'est ni un colis ni le code-barres d'une palette ne
        pose rien sur l'écran."""
        picking = self._outgoing_picking([(self.product_plain, 30)])
        screen = self._scan_screen(picking)
        screen._barcode_scanned = "INCONNU-444"
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertFalse(screen.package_id)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
