# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""« + N » sur une sortie armée : la palette d'abord.

Sonde du 29 octobre 2026 (sortie MKZ d'une palette de 40, écran ouvert sans
scan) : le bouton « + N » d'une carte de mouvement en attente comptait la
palette réservée comme scannée, sans palette lue ; la sortie se validait et la
palette partait. Sur une sortie armée d'une société 3PL, il ne compte plus que
les lignes de la palette de l'écran.
"""

from datetime import date

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import Form, tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

REFUSAL = 'Scan the pallet before "+ N".'


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestPlusNPalletScan(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier 387",
                "login": "magasinier.387",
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
        cls.product = cls._make_product("Article 387", "PN-387")
        cls.product.tracking = "lot"
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-387", "product_id": cls.product.id}
        )
        cls.pallet_p = cls._make_owned_pallet(40, "P40")
        cls.pallet_q = cls._make_owned_pallet(30, "Q30")
        cls.product_without_stock = cls._make_product("Article 387 B", "PN-387B")

    @classmethod
    def _make_owned_pallet(cls, cartons, name):
        pallet = cls._make_pallet(
            cls.product,
            cartons,
            owner=cls.alpha,
            expiry_date=date(2027, 5, 1),
            lot=cls.lot,
            name=name,
        )
        pallet.package_id.quant_ids.owner_id = cls.alpha
        return pallet

    def _outgoing_picking(self, cartons, product=None):
        product = product or self.product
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

    def _scan(self, screen, pallet):
        screen._barcode_scanned = pallet.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, pallet.package_id, screen.message)

    def _plus_n(self, screen, product=None):
        """Toucher « + N » sur la carte de l'article ; le refus, ou None."""
        product = product or self.product
        todo = screen.todo_line_ids.filtered(
            lambda line: line.product_id == product and line.qty_done_rest > 0
        )
        self.assertEqual(len(todo), 1, screen.todo_line_ids.mapped("qty_done_rest"))
        try:
            todo.operation_quantities()
        except UserError as error:
            return error.args[0]
        return None

    def _counted(self, picking):
        """{palette : (scannée, cartons)} des lignes de la sortie."""
        return {
            line.package_id: (line.barcode_scanned, line.qty_picked)
            for line in picking.move_line_ids
        }

    def test_plus_n_without_a_pallet_on_the_screen_counts_nothing(self):
        """Écran ouvert, aucune palette lue : « + N » refuse, rien n'est
        compté, et la palette ne sort pas."""
        self.assertTrue(self.picking_type_out.wms_scan_required)
        self.assertTrue(self.picking_type_out.company_id.wms_3pl)
        picking = self._outgoing_picking(40)
        screen = self._scan_screen(picking)
        self.assertFalse(screen.package_id)
        refusal = self._plus_n(screen)
        self.assertFalse(
            picking.move_line_ids.filtered("barcode_scanned"),
            "« + N » ne compte aucune ligne sans palette sur l'écran",
        )
        self.assertFalse(any(picking.move_line_ids.mapped("qty_picked")))
        self.assertEqual(refusal, REFUSAL)
        with self.assertRaises(UserError):
            picking.button_validate()
        self.assertNotEqual(picking.state, "done")
        for pallet in (self.pallet_p, self.pallet_q):
            self.assertEqual(pallet.package_id.quant_ids.location_id, self.shelf)

    def test_plus_n_counts_only_the_scanned_pallet(self):
        """Deux palettes réservées, l'une scannée : « + N » ne compte qu'elle ;
        l'autre reste à scanner. 50 cartons sur 70 : aucune palette n'est prise
        entière, le scan ne compte rien (décision de Rachid du 2 novembre
        2026) ; « + N » compte alors les 40 cartons de P, pas les seuls 20 que
        la réservation y avait mis."""
        picking = self._outgoing_picking(50)
        package_p = self.pallet_p.package_id
        package_q = self.pallet_q.package_id
        self.assertEqual(set(picking.move_line_ids.package_id), {package_p, package_q})
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        self.assertFalse(screen.product_qty, "une palette entamée n'est pas comptée")
        self.assertFalse(self._counted_quantities(picking))
        self._plus_n(screen)
        scanned = picking.move_line_ids.filtered("barcode_scanned")
        self.assertEqual(scanned.package_id, package_p)
        self.assertEqual(sum(scanned.mapped("qty_picked")), 40)
        self.assertEqual(self._counted(picking)[package_q], (False, 0))
        # Validée, la sortie laisse Q en reliquat : sa palette reste en rayon
        res = picking.button_validate()
        Form(
            self.env[res["res_model"]].with_context(**res["context"])
        ).save().process()
        self.assertEqual(picking.state, "done")
        self.assertNotIn(self.shelf, package_p.quant_ids.location_id)
        self.assertEqual(package_q.quant_ids.location_id, self.shelf)
        self.assertEqual(sum(package_q.quant_ids.mapped("quantity")), 30)
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 10)

    def test_plus_n_again_on_a_counted_pallet_refuses(self):
        """La palette de l'écran déjà comptée, l'autre en attente : un second
        « + N » n'a plus rien à compter et refuse, sans rien changer."""
        picking = self._outgoing_picking(50)
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        self.assertIsNone(self._plus_n(screen))
        counted = self._counted(picking)
        self.assertEqual(self._plus_n(screen), REFUSAL)
        self.assertEqual(self._counted(picking), counted)

    def test_plus_n_after_a_whole_pallet_counted_at_its_scan_refuses(self):
        """70 cartons : P, prise entière, est comptée dès son scan et quitte
        l'écran (décision de Rachid du 2 novembre 2026) ; « + N » n'a plus de
        palette lue et refuse, sans rien compter de Q."""
        picking = self._outgoing_picking(70)
        screen = self._scan_screen(picking)
        screen._barcode_scanned = self.pallet_p.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        counted = self._counted(picking)
        self.assertEqual(counted[self.pallet_p.package_id], (True, 40), screen.message)
        self.assertFalse(screen.package_id)
        self.assertEqual(self._plus_n(screen), REFUSAL)
        self.assertEqual(self._counted(picking), counted)

    def test_plus_n_on_a_card_without_lines_refuses(self):
        """Une carte sans ligne réservée (demande non servie) : « + N » refuse
        au lieu du seul avertissement de stock manquant."""
        picking = self._outgoing_picking(10, self.product_without_stock)
        self.assertFalse(picking.move_line_ids)
        screen = self._scan_screen(picking)
        self.assertEqual(self._plus_n(screen, self.product_without_stock), REFUSAL)
        self.assertFalse(picking.move_line_ids)

    def test_plus_n_unchanged_on_an_unarmed_type(self):
        """Type non armé : « + N » compte comme dans OCA, sans palette lue."""
        self.picking_type_out.wms_scan_required = False
        picking = self._outgoing_picking(40)
        screen = self._scan_screen(picking)
        self.assertIsNone(self._plus_n(screen))
        self.assertEqual(sum(self._counted_quantities(picking)), 40)

    def test_plus_n_unchanged_outside_a_3pl_company(self):
        """Société hors 3PL : sa sortie se valide comme dans Odoo, « + N »
        compte comme dans OCA."""
        self.env.company.wms_3pl = False
        picking = self._outgoing_picking(40)
        screen = self._scan_screen(picking)
        self.assertIsNone(self._plus_n(screen))
        self.assertEqual(sum(self._counted_quantities(picking)), 40)

    def _picked_pallet_line(self, picking):
        """La ligne de P déjà prélevée à sa réservation (20 sur 50) et
        scannée."""
        line = picking.move_line_ids.filtered(
            lambda ml: ml.package_id == self.pallet_p.package_id
        )
        self.assertEqual(len(line), 1)
        self.assertLess(line.quantity, 40)
        line.sudo().write({"qty_picked": line.quantity, "barcode_scanned": True})
        return line

    def test_plus_n_on_an_already_picked_line_goes_through(self):
        """La ligne de la palette lue déjà prélevée à sa réservation : « + N »
        met le reste libre de la palette sur une ligne neuve, scannée, et ne
        refuse pas (relecture 13, flux MKZ du cariste, décision du lead du
        04/11/2026)."""
        picking = self._outgoing_picking(50)
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        line = self._picked_pallet_line(picking)
        before = picking.move_line_ids
        self.assertIsNone(self._plus_n(screen))
        new = picking.move_line_ids - before
        self.assertTrue(new)
        self.assertEqual(new.package_id, self.pallet_p.package_id)
        self.assertTrue(all(new.mapped("barcode_scanned")))
        scanned = picking.move_line_ids.filtered("barcode_scanned")
        self.assertEqual(sum(scanned.mapped("qty_picked")), 40)
        self.assertIn(line, scanned)

    def test_plus_n_on_a_hand_chosen_pallet_still_refuses(self):
        """La même ligne prélevée, la palette choisie à la main sans être lue :
        « + N » refuse, et aucune ligne neuve ne reste."""
        picking = self._outgoing_picking(50)
        screen = self._scan_screen(picking)
        screen.package_id = self.pallet_p.package_id
        self.assertFalse(screen.wms_scanned_package_id)
        self._picked_pallet_line(picking)
        before = picking.move_line_ids
        self.assertEqual(self._plus_n(screen), REFUSAL)
        self.assertEqual(picking.move_line_ids, before)

    def _counted_quantities(self, picking):
        return [
            line.qty_picked for line in picking.move_line_ids if line.barcode_scanned
        ]
