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

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

PHOTO = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/"
    "aAAAAABJRU5ErkJggg=="
)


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

    def _photo_report(self, picking, planned):
        picking.user_id = self.picker
        self.picking_type_out.wms_swap_approval_required = True
        self.env["wms.pallet.issue.wizard"].with_user(self.picker).create({
            "picking_id": picking.id,
            "planned_package_id": planned.id,
            "photo": PHOTO,
            "physical_move_declaration": "never_moved",
        }).action_confirm()
        return self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
            ("planned_package_id", "=", planned.id),
        ], order="id desc", limit=1)

    def _approve_photo(self, picking, planned, replacement):
        report = self._photo_report(picking, planned)
        report.sudo().action_wms_approve_replacement(
            replacement, "Remplacement contrôlé"
        )
        return report

    def test_approved_successor_waits_for_previous_draft_quantity(self):
        """A typed quantity on an approved successor survives the next scan."""
        picking = self._delivery(((self.product_y, 10), (self.product_x, 10)))
        planned = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_y
        ).package_id[:1]
        successor = self._make_pallet(
            self.product_y, 20, self.alpha, name="Y-APPROVED-DRAFT"
        ).package_id
        successor.quant_ids.owner_id = self.alpha
        self._approve_photo(picking, planned, successor)
        self.assertFalse(picking.move_line_ids.filtered(
            lambda line: line.package_id == successor
        ))
        next_package = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_x
        ).package_id[:1]
        screen = self._scan_screen(picking)
        self._scan(screen, successor)
        self.assertEqual(screen.package_id, successor, screen.message)
        screen.product_qty = 6
        before = (
            screen.todo_line_id, screen.package_id, screen.product_id,
            screen.lot_id, screen.product_qty, screen.wms_swap_reason,
            screen.guided_product_id, screen.guided_lot_id,
            screen.guided_location_id, screen.wms_scanned_package_id,
        )
        self._scan(screen, next_package)
        self.assertEqual(before, (
            screen.todo_line_id, screen.package_id, screen.product_id,
            screen.lot_id, screen.product_qty, screen.wms_swap_reason,
            screen.guided_product_id, screen.guided_lot_id,
            screen.guided_location_id, screen.wms_scanned_package_id,
        ))
        self.assertFalse(self._picked(picking, successor))
        self.assertFalse(self._picked(picking, next_package))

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

    def test_each_reserved_pallet_has_its_own_remaining_quantity(self):
        picking = self._picking()
        screen = self._scan_screen(picking)
        packages = picking.move_line_ids.package_id
        for package in packages:
            self.assertIn(package.name, screen.wms_admissible_picks_html)
        self.assertIn(self.shelf.display_name, screen.wms_admissible_picks_html)
        self.assertIn("10", screen.wms_admissible_picks_html)

        package = packages.filtered(lambda item: item.name.endswith("-Y1"))
        self._scan(screen, package)
        self.assertNotIn(package.name, screen.wms_admissible_picks_html)
        self.assertIn("Y2", screen.wms_admissible_picks_html)

    def test_replacement_count_hides_fulfilled_original(self):
        replacement = self._make_pallet(
            self.product_x, 10, owner=self.alpha,
            expiry_date=date(2027, 5, 2), name="X2",
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        picking = self._delivery(((self.product_x, 10),))
        original = picking.move_line_ids.package_id
        screen = self._scan_screen(picking)
        self.assertIn(original.name, screen.wms_admissible_picks_html)

        self._scan(screen, replacement)
        screen.product_qty = 10
        screen.wms_swap_reason = "Original inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(picking.move_ids.qty_picked, 10)
        self.assertNotIn(original.name, screen.wms_admissible_picks_html)

    def test_replacement_consumes_only_its_named_original(self):
        second = self._make_pallet(
            self.product_x, 10, owner=self.alpha,
            expiry_date=date(2027, 5, 2), name="X2",
        ).package_id
        second.quant_ids.owner_id = self.alpha
        picking = self._delivery(((self.product_x, 20),))
        originals = picking.move_line_ids.package_id
        self.assertEqual(len(originals), 2)
        self.assertIn(second, originals)
        replacement = self._make_pallet(
            self.product_x, 10, owner=self.alpha,
            expiry_date=date(2027, 5, 3), name="X3",
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        screen = self._scan_screen(picking)
        self._scan(screen, replacement)
        screen.product_qty = 10
        screen.wms_swap_reason = "Original inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)

        counted = picking.move_line_ids.filtered(
            lambda line: line.package_id == replacement and line.qty_picked
        )
        self.assertEqual(len(counted), 1)
        replaced = counted.wms_swap_replaced_package_id
        other = originals - replaced
        self.assertEqual(len(other), 1)
        self.assertEqual(picking.move_ids.qty_picked, 10)
        self.assertNotIn(replaced.name, screen.wms_admissible_picks_html)
        self.assertIn(other.name, screen.wms_admissible_picks_html)
        self.assertEqual(
            screen.wms_admissible_picks_html.count('class="wms_admissible_pick"'), 1
        )

    def test_same_product_different_lot_switches_guided_card(self):
        product = self._make_product("Article deux lots", "PCL-532")
        product.tracking = "lot"
        lots = self.env["stock.lot"].create([
            {"name": name, "product_id": product.id}
            for name in ("PCL-LOT-A", "PCL-LOT-B")
        ])
        for lot in lots:
            pallet = self._make_pallet(
                product, 10, owner=self.alpha, lot=lot, name=lot.name
            )
            pallet.package_id.quant_ids.owner_id = self.alpha
        group = self.picking_type_out.barcode_option_group_id
        group.source_pending_moves = "move_line_ids"
        group.option_ids.filtered(
            lambda option: option.field_name == "lot_id"
        ).forced = True
        picking = self._delivery(((product, 20),))
        screen = self._scan_screen(picking)
        self.assertEqual(len(screen.todo_line_ids), 2)
        other = (screen.todo_line_ids - screen.todo_line_id)[:1]
        package = other.line_ids.package_id
        expected_lot = other.lot_id
        self.assertIn(package.name, screen.wms_admissible_picks_html)

        self._scan(screen, package)
        self.assertEqual(self._picked(picking, package), 10)
        self.assertEqual(
            picking.move_line_ids.filtered(
                lambda line: line.package_id == package and line.qty_picked
            ).lot_id,
            expected_lot,
        )

    def test_multi_lot_pallet_waits_for_native_lot_choice(self):
        product = self._make_product("Article palette deux lots", "PCL-MULTI")
        product.tracking = "lot"
        lot_a, lot_b = self.env["stock.lot"].create([
            {"name": name, "product_id": product.id}
            for name in ("PCL-MULTI-A", "PCL-MULTI-B")
        ])
        pallet = self._make_pallet(product, 5, self.alpha, lot=lot_a, name="MULTI")
        pallet.package_id.quant_ids.owner_id = self.alpha
        self.env["stock.quant"].create({
            "product_id": product.id,
            "location_id": self.shelf.id,
            "quantity": 5,
            "package_id": pallet.package_id.id,
            "lot_id": lot_b.id,
            "owner_id": self.alpha.id,
        })
        pallet.write({
            "carton_qty": 10,
            "lot_line_ids": [Command.create({"lot_id": lot_b.id, "carton_qty": 5})],
        })
        group = self.picking_type_out.barcode_option_group_id
        group.source_pending_moves = "move_line_ids"
        group.option_ids.filtered(
            lambda option: option.field_name == "lot_id"
        ).forced = True
        picking = self._delivery(((self.product_x, 10), (product, 10)))
        screen = self._scan_screen(picking)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)

        self._scan(screen, pallet.package_id)
        self.assertEqual(screen.todo_line_id.product_id, product)
        self.assertFalse(screen.lot_id, "the package must not select either lot")
        self.assertEqual(screen.package_id, pallet.package_id)
        self.assertFalse(self._picked(picking, pallet.package_id))

    def test_multi_lot_form_choice_routes_to_selected_lot(self):
        product = self._make_product("Article choix manuel de lot", "PCL-FORM")
        product.tracking = "lot"
        lot_a, lot_b = self.env["stock.lot"].create([
            {"name": name, "product_id": product.id}
            for name in ("PCL-FORM-A", "PCL-FORM-B")
        ])
        pallet = self._make_pallet(product, 5, self.alpha, lot=lot_a, name="FORM")
        pallet.package_id.quant_ids.owner_id = self.alpha
        self.env["stock.quant"].create({
            "product_id": product.id,
            "location_id": self.shelf.id,
            "quantity": 5,
            "package_id": pallet.package_id.id,
            "lot_id": lot_b.id,
            "owner_id": self.alpha.id,
        })
        pallet.write({
            "carton_qty": 10,
            "lot_line_ids": [Command.create({"lot_id": lot_b.id, "carton_qty": 5})],
        })
        group = self.picking_type_out.barcode_option_group_id
        group.source_pending_moves = "move_line_ids"
        group.option_ids.filtered(
            lambda option: option.field_name == "lot_id"
        ).forced = True
        picking = self._delivery(((self.product_x, 10), (product, 10)))
        screen = self._scan_screen(picking)
        self._scan(screen, pallet.package_id)
        self.assertFalse(screen.lot_id)
        screen.manual_entry = True
        screen.lot_id = lot_b
        screen.onchange_wms_stale_proposal()
        self.assertEqual(screen.todo_line_id.lot_id, lot_b)
        self.assertEqual(screen.package_id, pallet.package_id)
        screen.product_qty = 5
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(
            sum(picking.move_line_ids.filtered(
                lambda line: line.package_id == pallet.package_id
                and line.lot_id == lot_b
            ).mapped("qty_picked")),
            5,
        )

    def test_pending_and_refused_replacement_show_blocked_status(self):
        product = self._make_product("Article choix suspendu", "PCL-APP")
        first = self._make_pallet(
            product, 12, self.alpha, expiry_date=date(2027, 5, 1), name="A"
        ).package_id
        second = self._make_pallet(
            product, 8, self.alpha, expiry_date=date(2027, 5, 2), name="B"
        ).package_id
        for package in (first, second):
            package.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_swap_approval_required = True
        picking = self._delivery(((product, 20),))
        self.assertEqual(picking.move_line_ids.package_id, first | second)
        replacement = self._make_pallet(
            product, 12, self.alpha, expiry_date=date(2027, 5, 3), name="C"
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        screen = self._scan_screen(picking)
        self._scan(screen, replacement)
        screen.product_qty = 4
        screen.wms_swap_reason = "Palette inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        swap = picking.move_line_ids.filtered(
            lambda line: line.package_id == replacement and line.qty_picked
        )
        self.assertEqual(swap.wms_swap_approval_state, "pending")
        original = swap.wms_swap_replaced_package_id
        other = (first | second) - original
        html = screen.wms_admissible_picks_html
        self.assertIn("Replacement awaiting approval", html)
        self.assertIn(original.name, html)
        self.assertIn(other.name, html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 1)

        swap.sudo().action_wms_swap_refuse()
        self.env.invalidate_all()
        html = screen.wms_admissible_picks_html
        self.assertIn("Replacement refused", html)
        self.assertIn("Correct its line", html)
        self.assertIn(other.name, html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 1)
        swap.sudo().unlink()
        html = screen.wms_admissible_picks_html
        self.assertNotIn("Replacement refused", html)
        self.assertIn(original.name, html)
        self.assertIn(other.name, html)

    def test_photo_report_projects_only_approved_live_successor(self):
        product = self._make_product("Article issue à reprendre", "PCL-PHOTO")
        first = self._make_pallet(
            product, 12, self.alpha, expiry_date=date(2027, 5, 1), name="A"
        ).package_id
        second = self._make_pallet(
            product, 8, self.alpha, expiry_date=date(2027, 5, 2), name="B"
        ).package_id
        for package in (first, second):
            package.quant_ids.owner_id = self.alpha
        self.picking_type_out.wms_swap_approval_required = True
        picking = self._delivery(((product, 20),))
        picking.user_id = self.picker
        self.assertEqual(
            set(picking.move_line_ids.package_id.ids), {first.id, second.id}
        )
        replacement = self._make_pallet(
            product, 12, self.alpha, expiry_date=date(2027, 5, 3), name="C"
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        screen = self._scan_screen(picking)
        self.env["wms.pallet.issue.wizard"].with_user(self.picker).create({
            "picking_id": picking.id,
            "planned_package_id": first.id,
            "photo": PHOTO,
            "physical_move_declaration": "never_moved",
        }).action_confirm()
        self.env.invalidate_all()
        html = screen.wms_admissible_picks_html
        self.assertIn("Photo report awaiting a decision", html)
        self.assertIn(first.name, html)
        self.assertIn(second.name, html)
        self.assertNotIn('<strong>%s</strong>' % replacement.name, html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 1)

        report = self.env["wms.pallet.issue.report"].search([
            ("picking_id", "=", picking.id),
        ])
        report.sudo().action_wms_approve_replacement(
            replacement, "Remplacement contrôlé"
        )
        self.env.invalidate_all()
        html = screen.wms_admissible_picks_html
        self.assertNotIn("Photo report awaiting a decision", html)
        self.assertNotIn('<strong>%s</strong>' % first.name, html)
        self.assertIn('<strong>%s</strong>' % replacement.name, html)
        self.assertIn(second.name, html)
        self.assertIn("12 Units", html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 2)

        self._scan(screen, replacement)
        screen.product_qty = 4
        self.assertTrue(screen.action_confirm(), screen.message)
        self.env.invalidate_all()
        html = screen.wms_admissible_picks_html
        self.assertIn('<strong>%s</strong>' % replacement.name, html)
        self.assertEqual(html.count("8 Units"), 2)

        self._scan(screen, replacement)
        screen.product_qty = 8
        self.assertTrue(screen.action_confirm(), screen.message)
        self.env.invalidate_all()
        html = screen.wms_admissible_picks_html
        self.assertNotIn("Approved replacement changed", html)
        self.assertNotIn(replacement.name, html)
        self.assertIn(second.name, html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 1)

    def test_approved_successor_scans_from_another_product_card(self):
        product = self._make_product("Article successeur guidé", "PCL-ROUTE")
        planned = self._make_pallet(product, 10, self.alpha, name="A").package_id
        planned.quant_ids.owner_id = self.alpha
        picking = self._delivery(((self.product_x, 10), (product, 10)))
        replacement = self._make_pallet(
            product, 10, self.alpha, name="C"
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        self._approve_photo(picking, planned, replacement)
        screen = self._scan_screen(picking)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertIn(replacement.name, screen.wms_admissible_picks_html)

        self._scan(screen, replacement)
        self.assertEqual(screen.todo_line_id.product_id, product)
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(self._picked(picking, replacement), 10)

    def test_different_lot_successor_asks_for_instruction_without_count(self):
        product = self._make_product("Article successeur autre lot", "PCL-DIFFLOT")
        product.tracking = "lot"
        lot_a, lot_b = self.env["stock.lot"].create([
            {"name": name, "product_id": product.id}
            for name in ("PCL-DIFFLOT-A", "PCL-DIFFLOT-B")
        ])
        planned = self._make_pallet(
            product, 10, self.alpha, lot=lot_a, name="A"
        ).package_id
        planned.quant_ids.owner_id = self.alpha
        picking = self._delivery(((self.product_x, 10), (product, 10)))
        replacement = self._make_pallet(
            product, 10, self.alpha, lot=lot_b, name="B"
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        group = self.picking_type_out.barcode_option_group_id
        group.source_pending_moves = "move_line_ids"
        group.option_ids.filtered(
            lambda option: option.field_name == "lot_id"
        ).forced = True
        self._approve_photo(picking, planned, replacement)
        screen = self._scan_screen(picking)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        html = screen.wms_admissible_picks_html
        self.assertIn(replacement.name, html)
        self.assertIn("different lot", html)
        self.assertIn("Ask the coordinator", html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 1)
        self.assertIn(picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_x
        ).package_id.name, html)

        self._scan(screen, replacement)
        self.assertIn("Ask the coordinator", screen.message)
        self.assertFalse(screen.package_id)
        self.assertFalse(screen.wms_scanned_package_id)
        self.assertEqual(self._picked(picking, replacement), 0)
        other = picking.move_line_ids.filtered(
            lambda line: line.product_id == self.product_x
        ).package_id
        self._scan_and_count(screen, other)
        self.assertEqual(
            self._picked(picking, other), 10,
            (screen.message, screen.step),
        )
        # The confirmation guard still protects a populated/forced form.
        screen.manual_entry = True
        screen.package_id = replacement
        screen.product_id = product
        screen.lot_id = lot_b
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        self.assertIn("Ask the coordinator", screen.message)
        self.assertEqual(screen.package_id, replacement)
        self.assertEqual(screen.lot_id, lot_b)
        self.assertEqual(screen.product_qty, 10)
        self.assertEqual(self._picked(picking, replacement), 0)

    def test_unsupported_scan_preserves_unfinished_pallet(self):
        product_a = self._make_product("Article brouillon A", "PCL-DRAFT-A")
        product_b = self._make_product("Article bloqué B", "PCL-DRAFT-B")
        product_a.tracking = product_b.tracking = "lot"
        a1, a2 = self.env["stock.lot"].create([
            {"name": name, "product_id": product_a.id}
            for name in ("PCL-DRAFT-A1", "PCL-DRAFT-A2")
        ])
        b1, b2 = self.env["stock.lot"].create([
            {"name": name, "product_id": product_b.id}
            for name in ("PCL-DRAFT-B1", "PCL-DRAFT-B2")
        ])
        pallet_a = self._make_pallet(
            product_a, 5, self.alpha, lot=a1, name="DRAFT-A"
        )
        pallet_a.package_id.quant_ids.owner_id = self.alpha
        self.env["stock.quant"].create({
            "product_id": product_a.id, "location_id": self.shelf.id,
            "quantity": 5, "package_id": pallet_a.package_id.id,
            "lot_id": a2.id, "owner_id": self.alpha.id,
        })
        pallet_a.write({
            "carton_qty": 10,
            "lot_line_ids": [Command.create({"lot_id": a2.id, "carton_qty": 5})],
        })
        planned_b = self._make_pallet(
            product_b, 10, self.alpha, lot=b1, name="DRAFT-B"
        ).package_id
        planned_b.quant_ids.owner_id = self.alpha
        picking = self._delivery(((product_a, 3), (product_b, 10)))
        successor_b = self._make_pallet(
            product_b, 10, self.alpha, lot=b2, name="DRAFT-C"
        ).package_id
        successor_b.quant_ids.owner_id = self.alpha
        group = self.picking_type_out.barcode_option_group_id
        group.source_pending_moves = "move_line_ids"
        group.option_ids.filtered(
            lambda option: option.field_name == "lot_id"
        ).forced = True
        self._approve_photo(picking, planned_b, successor_b)
        screen = self._scan_screen(picking)
        self._scan(screen, pallet_a.package_id)
        self.assertEqual(screen.package_id, pallet_a.package_id, screen.message)
        self.assertFalse(screen.lot_id)
        screen.product_qty = 3
        screen.wms_swap_reason = "Brouillon A conservé"
        before = (
            screen.todo_line_id.product_id, screen.package_id,
            screen.product_id, screen.lot_id, screen.product_qty,
            screen.wms_proposed_qty, screen.wms_scanned_package_id,
            screen.wms_swap_reason, screen.location_id,
        )
        card = (
            screen.todo_line_id, screen.guided_product_id, screen.guided_lot_id,
            screen.guided_location_id,
        )
        self._scan(screen, successor_b)
        self.assertEqual(card, (
            screen.todo_line_id, screen.guided_product_id, screen.guided_lot_id,
            screen.guided_location_id,
        ))
        self.assertIn("Ask the coordinator", screen.message)
        self.assertIn(successor_b.name, screen.message)
        self.assertEqual(before, (
            screen.todo_line_id.product_id, screen.package_id,
            screen.product_id, screen.lot_id, screen.product_qty,
            screen.wms_proposed_qty, screen.wms_scanned_package_id,
            screen.wms_swap_reason, screen.location_id,
        ))
        self.assertEqual(self._picked(picking, pallet_a.package_id), 0)
        self.assertEqual(self._picked(picking, successor_b), 0)
        self.assertFalse(screen.action_confirm())
        self.assertEqual(self._picked(picking, successor_b), 0)

    def test_multi_lot_successor_is_not_offered_as_guided_pick(self):
        product = self._make_product("Article successeur multi lot", "PCL-PHOTOML")
        product.tracking = "lot"
        lot_a, lot_b, lot_c = self.env["stock.lot"].create([
            {"name": name, "product_id": product.id}
            for name in ("PCL-PHOTOML-A", "PCL-PHOTOML-B", "PCL-PHOTOML-C")
        ])
        planned = self._make_pallet(
            product, 10, self.alpha, lot=lot_a, name="A"
        ).package_id
        planned.quant_ids.owner_id = self.alpha
        picking = self._delivery(((product, 10),))
        successor = self._make_pallet(
            product, 6, self.alpha, lot=lot_b, name="C"
        )
        successor.package_id.quant_ids.owner_id = self.alpha
        self.env["stock.quant"].create({
            "product_id": product.id, "location_id": self.shelf.id,
            "quantity": 4, "package_id": successor.package_id.id,
            "lot_id": lot_c.id, "owner_id": self.alpha.id,
        })
        successor.write({
            "carton_qty": 10,
            "lot_line_ids": [Command.create({"lot_id": lot_c.id, "carton_qty": 4})],
        })
        group = self.picking_type_out.barcode_option_group_id
        group.source_pending_moves = "move_line_ids"
        group.option_ids.filtered(
            lambda option: option.field_name == "lot_id"
        ).forced = True
        self._approve_photo(picking, planned, successor.package_id)
        screen = self._scan_screen(picking)
        html = screen.wms_admissible_picks_html
        self.assertIn(successor.package_id.name, html)
        self.assertIn("several lots", html)
        self.assertIn("Ask the coordinator", html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 0)

        self._scan(screen, successor.package_id)
        self.assertIn("Ask the coordinator", screen.message)
        self.assertFalse(screen.package_id)
        self.assertFalse(screen.wms_scanned_package_id)
        self.assertEqual(self._picked(picking, successor.package_id), 0)
        # A lot forced later cannot turn this unsupported scan into a pick.
        screen.manual_entry = True
        screen.package_id = successor.package_id
        screen.product_id = product
        screen.lot_id = lot_c
        screen.onchange_wms_stale_proposal()
        screen.product_qty = 4
        self.assertFalse(screen.action_confirm())
        self.assertIn("Ask the coordinator", screen.message)
        self.assertEqual(screen.package_id, successor.package_id)
        self.assertEqual(screen.product_qty, 4)
        self.assertEqual(self._picked(picking, successor.package_id), 0)

    def test_shared_successor_has_one_physical_stock_budget(self):
        product = self._make_product("Article successeur partagé", "PCL-SHARE")
        roots = self.env["stock.package"]
        for name in ("A", "B"):
            package = self._make_pallet(
                product, 10, self.alpha, name=name
            ).package_id
            package.quant_ids.owner_id = self.alpha
            roots |= package
        picking = self._delivery(((product, 20),))
        self.assertEqual(set(picking.move_line_ids.package_id.ids), set(roots.ids))
        replacement = self._make_pallet(
            product, 15, self.alpha, name="C"
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        for root in roots:
            self._approve_photo(picking, root, replacement)
        screen = self._scan_screen(picking)
        html = screen.wms_admissible_picks_html
        self.assertEqual(html.count('<strong>%s</strong>' % replacement.name), 1)
        for root in roots:
            self.assertIn(root.name, html)
        self.assertEqual(html.count("10 Units"), 1)
        self.assertNotIn("5 Units", html)
        self.assertIn("waits for the preceding allocation", html)

        self._scan(screen, replacement)
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(self._picked(picking, replacement), 10)
        self.env.invalidate_all()
        html = screen.wms_admissible_picks_html
        self.assertIn("Approved replacement unavailable", html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 0)
        self._scan(screen, replacement)
        screen.product_qty = 5
        with self.assertRaisesRegex(UserError, "insufficient free stock"):
            screen.action_confirm()
        self.assertEqual(self._picked(picking, replacement), 10)

    def test_successor_reserved_elsewhere_is_not_ready(self):
        product = self._make_product("Article successeur occupé", "PCL-BUSY")
        planned = self._make_pallet(product, 12, self.alpha, name="A").package_id
        planned.quant_ids.owner_id = self.alpha
        picking = self._delivery(((product, 12),))
        replacement = self._make_pallet(
            product, 12, self.alpha, name="C"
        ).package_id
        replacement.quant_ids.owner_id = self.alpha
        self._approve_photo(picking, planned, replacement)
        elsewhere = self._delivery(((product, 12),))
        self.assertEqual(elsewhere.move_line_ids.package_id, replacement)
        screen = self._scan_screen(picking)
        html = screen.wms_admissible_picks_html
        self.assertIn("Approved replacement unavailable", html)
        self.assertEqual(html.count('class="wms_admissible_pick"'), 0)

    def test_resumed_original_keeps_allocated_lot(self):
        product = self._make_product("Article lot de reprise", "PCL-LOT-RETURN")
        product.tracking = "lot"
        lot_a, lot_b = self.env["stock.lot"].create([
            {"name": name, "product_id": product.id}
            for name in ("PCL-RETURN-A", "PCL-RETURN-B")
        ])
        pallet = self._make_pallet(product, 5, self.alpha, lot=lot_a, name="A")
        pallet.package_id.quant_ids.owner_id = self.alpha
        self.env["stock.quant"].create({
            "product_id": product.id, "location_id": self.shelf.id,
            "quantity": 5, "package_id": pallet.package_id.id,
            "lot_id": lot_b.id, "owner_id": self.alpha.id,
        })
        pallet.write({
            "carton_qty": 10,
            "lot_line_ids": [Command.create({"lot_id": lot_b.id, "carton_qty": 5})],
        })
        picking = self._delivery(((product, 6),))
        self.assertEqual(set(picking.move_line_ids.lot_id.ids), {lot_a.id, lot_b.id})
        report = self._photo_report(picking, pallet.package_id)
        report.sudo().action_wms_allow_original("Palette contrôlée")
        screen = self._scan_screen(picking)
        html = screen.wms_admissible_picks_html
        self.assertIn(lot_a.name, html)
        self.assertIn(lot_b.name, html)
        self.assertIn("5 Units", html)
        self.assertIn("1 Units", html)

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
