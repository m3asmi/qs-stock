# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Sortie guidée : la palette d'une autre carte du bon fait passer l'écran
sur cette carte (tâche 532).

L'écran guidé d'OCA ne montre qu'une carte à la fois. Une palette réservée
sur une autre carte du même bon était refusée « Wrong product »
(``stock_barcodes``, ``_check_guided_values``) : le magasinier devait changer
de carte à la main avant de la scanner. Sous le scan bloquant d'une sortie
3PL, l'écran va sur la carte de la palette, puis lit la palette comme si le
magasinier y était allé.
"""

from datetime import date

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestGuidedExitFollowCard(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier Cartes",
                "login": "magasinier.cartes.532",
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
        cls.product_x = cls._make_product("Article Carte X", "PCX-532")
        cls.product_y = cls._make_product("Article Carte Y", "PCY-532")
        cls.product_free = cls._make_product("Article Hors Bon", "PCF-532")
        pallets = [
            cls._make_pallet(
                product, 10, owner=cls.alpha, expiry_date=date(2027, 5, 1), name=n
            )
            for product, n in (
                (cls.product_x, "X1"),
                (cls.product_y, "Y1"),
                (cls.product_y, "Y2"),
                (cls.product_free, "F1"),
            )
        ]
        for pallet in pallets:
            pallet.package_id.quant_ids.owner_id = cls.alpha
        cls.free_package = pallets[-1].package_id

    def _picking(self):
        # X : une palette ; Y : deux palettes, pour que sa carte reste à faire
        # après le scan de l'une d'elles.
        picking = self._delivery(((self.product_x, 10), (self.product_y, 20)))
        self.assertEqual(len(picking.move_line_ids.package_id), 3)
        return picking

    def _delivery(self, lines):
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
                            "product_uom_qty": qty,
                            "uom_id": product.uom_id.id,
                            "location_id": self.stock.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                    for product, qty in lines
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

    def _scan(self, screen, package):
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _cards(self, screen):
        """La carte courante et une autre carte du bon, avec une palette de
        cette autre carte."""
        current = screen.todo_line_id
        self.assertTrue(current)
        other = screen.todo_line_ids - current
        self.assertEqual(len(other), 1)
        # Les cartes sont recréées à chaque comptage : on les suit par article.
        self.assertEqual(current.product_id, self.product_x)
        self.assertEqual(other.product_id, self.product_y)
        return current, other, other.line_ids.package_id[:1]

    def _picked(self, picking, package):
        lines = picking.move_line_ids.filtered(lambda ml: ml.package_id == package)
        return sum(lines.mapped("qty_picked"))

    def test_pallet_of_another_card_switches_to_that_card(self):
        picking = self._picking()
        screen = self._scan_screen(picking)
        _current, _other, package = self._cards(screen)
        self._scan(screen, package)
        self.assertEqual(screen.todo_line_id.product_id, self.product_y, screen.message)
        self.assertEqual(self._picked(picking, package), 10, screen.message)
        self.assertNotIn("Wrong product", screen.message or "")

    def test_switch_counts_as_moving_to_the_card_then_scanning(self):
        """Le même bon, où le magasinier va d'abord sur la carte : même
        résultat qu'avec le scan direct."""
        picking = self._picking()
        screen = self._scan_screen(picking)
        _current, other, package = self._cards(screen)
        screen.determine_todo_action(forced_todo_line=other)
        self._scan(screen, package)
        self.assertEqual(screen.todo_line_id.product_id, self.product_y, screen.message)
        self.assertEqual(self._picked(picking, package), 10, screen.message)

    def test_pallet_of_no_card_is_still_refused(self):
        picking = self._picking()
        screen = self._scan_screen(picking)
        self._cards(screen)
        self._scan(screen, self.free_package)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertNotIn(self.free_package, picking.move_line_ids.package_id)
        # Comme avant : le scan ne la prend pas, la confirmation la refuse.
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        self.assertIn("(Wrong product)", screen.message or "")
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertNotIn(self.free_package, picking.move_line_ids.package_id)

    def test_pallet_of_the_current_card_is_counted_there(self):
        picking = self._picking()
        screen = self._scan_screen(picking)
        current, _other, _package = self._cards(screen)
        package = current.line_ids.package_id[:1]
        product = current.product_id
        self._scan(screen, package)
        self.assertEqual(self._picked(picking, package), 10, screen.message)
        counted = picking.move_line_ids.filtered(lambda ml: ml.package_id == package)
        self.assertEqual(counted.product_id, product)

    def test_no_switch_without_the_blocking_exit_scan(self):
        self.picking_type_out.wms_scan_required = False
        picking = self._picking()
        screen = self._scan_screen(picking)
        _current, _other, package = self._cards(screen)
        self._scan(screen, package)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertIn("(Wrong product)", screen.message or "")
        self.assertFalse(self._picked(picking, package))

    def test_no_switch_outside_a_3pl_company(self):
        self.picking_type_out.company_id.wms_3pl = False
        picking = self._picking()
        screen = self._scan_screen(picking)
        _current, _other, package = self._cards(screen)
        self._scan(screen, package)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertIn("(Wrong product)", screen.message or "")
        self.assertFalse(self._picked(picking, package))

    def _scan_and_count(self, screen, package):
        self._scan(screen, package)
        if screen.package_id == package and not screen.wms_proposed_qty:
            screen.product_qty = 10
            screen.action_confirm()

    def test_no_switch_on_a_screen_that_is_not_guided(self):
        """Hors du mode guidé, l'écran a des cartes, et une carte courante
        quand le « +N » d'une carte la pose (``_refresh_todo_records_keep_screen``
        d'OCA, sans condition de mode) : la palette d'une autre carte ne la
        change pas, et compte sur sa propre ligne."""
        self.picking_type_out.barcode_option_group_id.barcode_guided_mode = False
        picking = self._picking()
        screen = self._scan_screen(picking)
        self.assertEqual(len(screen.todo_line_ids), 2)
        card_y = screen.todo_line_ids.filtered(
            lambda todo: todo.product_id == self.product_y
        )
        screen.todo_line_id = card_y
        x_package = picking.move_line_ids.filtered(
            lambda ml: ml.product_id == self.product_x
        ).package_id
        self._scan_and_count(screen, x_package)
        self.assertEqual(self._picked(picking, x_package), 10, screen.message)
        self.assertEqual(screen.todo_line_id.product_id, self.product_y)

    def test_free_pallet_of_another_card_product_does_not_switch(self):
        """Une palette libre de l'article d'une autre carte : aucune carte ne
        la réserve, l'écran reste sur la sienne, comme avant."""
        picking = self._picking()
        screen = self._scan_screen(picking)
        self._cards(screen)
        free_y = self._make_pallet(
            self.product_y, 10, owner=self.alpha, expiry_date=date(2027, 5, 1), name="Y9"
        ).package_id
        free_y.quant_ids.owner_id = self.alpha
        self._scan(screen, free_y)
        self.assertEqual(screen.package_id, free_y, screen.message)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x, screen.message)
        self.assertFalse(self._picked(picking, free_y))
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        # Le refus nomme la ligne de son article (tâche 538).
        self.assertIn("on another line of this transfer", screen.message or "")
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertNotIn(free_y, picking.move_line_ids.package_id)

    def test_mixed_pallet_of_another_card_does_not_switch(self):
        """Une palette à deux articles ne pose aucun article à l'écran : pas de
        carte à suivre."""
        product_z = self._make_product("Article Carte Z", "PCZ-532")
        mixed = self.env["stock.package"].create({"name": "PACK-532-MIXTE"})
        for product in (product_z, self.product_free):
            self.env["stock.quant"].create(
                {
                    "product_id": product.id,
                    "location_id": self.shelf.id,
                    "quantity": 5,
                    "package_id": mixed.id,
                    "owner_id": self.alpha.id,
                }
            )
        picking = self._delivery(((self.product_x, 10), (product_z, 5)))
        self.assertIn(mixed, picking.move_line_ids.package_id)
        screen = self._scan_screen(picking)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self._scan(screen, mixed)
        self.assertEqual(screen.package_id, mixed, screen.message)
        self.assertFalse(screen.product_id, screen.message)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertFalse(self._picked(picking, mixed))

    def test_pallet_barcode_of_another_card_switches_too(self):
        """Lue par son code-barres de palette plutôt que par le nom de son
        colis, la palette d'une autre carte y fait passer l'écran aussi."""
        picking = self._picking()
        screen = self._scan_screen(picking)
        _current, _other, package = self._cards(screen)
        pallet = self.env["wms.pallet"].search([("package_id", "=", package.id)])
        self.assertEqual(len(pallet), 1)
        self.assertTrue(pallet.barcode)
        self.assertNotEqual(pallet.barcode, package.name)
        screen._barcode_scanned = pallet.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.todo_line_id.product_id, self.product_y, screen.message)
        self.assertEqual(self._picked(picking, package), 10, screen.message)
