# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Sortie armée : une palette ne sort que scannée.

En saisie manuelle, la palette choisie dans le champ « Palette » de l'écran
partait avec ses lignes comptées comme scannées, et la sortie se validait ; le
rangement, lui, n'accepte que la palette lue d'un code. Décision de Rachid du
30 octobre 2026 : le scan est exigé à la sortie d'une palette.
"""

from datetime import date
from pathlib import Path

from lxml import etree

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import Form, tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase
from odoo.addons.wms_scan_enforce.models.stock_move_line import with_scan_mark_guard

CHOSEN_BY_HAND = "was chosen by hand"
PLUS_N_REFUSAL = 'Scan the pallet before "+ N".'


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestExitPalletScanRequired(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier 390",
                "login": "magasinier.390",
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
        cls.product = cls._make_product("Article 390", "PN-390")
        cls.product.tracking = "lot"
        cls.lot = cls.env["stock.lot"].create(
            {"name": "LOT-390", "product_id": cls.product.id}
        )
        cls.pallet_p = cls._make_owned_pallet(40, "P40")
        cls.pallet_q = cls._make_owned_pallet(30, "Q30")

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

    def _outgoing_picking(self):
        """Une sortie de 70 cartons : les palettes P et Q y sont réservées."""
        picking = self._exit(70)
        self.assertEqual(
            picking.move_line_ids.package_id,
            self.pallet_p.package_id | self.pallet_q.package_id,
        )
        return picking

    def _exit(self, cartons):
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
                            "product_id": self.product.id,
                            "product_uom_qty": cartons,
                            "uom_id": self.product.uom_id.id,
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

    def _screen(self, action):
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _scan_screen(self, picking):
        return self._screen(picking.with_user(self.picker).action_barcode_scan())

    def _scan(self, screen, pallet):
        """Scanner le code de la palette, comme le fait le client web."""
        screen._barcode_scanned = pallet.package_id.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, pallet.package_id, screen.message)

    def _scan_whole(self, screen, pallet):
        """Une palette que la sortie prend entière : son scan la compte, sans
        saisie ni « Enregistrer » (décision de Rachid du 2 novembre 2026)."""
        package = pallet.package_id
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(
            self._scanned_qty(screen.picking_id, pallet),
            pallet.carton_qty,
            screen.message,
        )
        self.assertNotEqual(screen.package_id, package, "l'écran laisse la palette")
        self.assertFalse(screen.product_qty)

    def _partial_exit(self):
        """Une sortie de 50 cartons sur P et Q (70) : aucune n'est prise entière,
        chaque palette se saisit."""
        picking = self._exit(50)
        self.assertEqual(
            picking.move_line_ids.package_id,
            self.pallet_p.package_id | self.pallet_q.package_id,
        )
        return picking

    def _scanned_qty(self, picking, pallet):
        """Les cartons comptés de la palette (``qty_picked`` : ``quantity``
        garde la réservation)."""
        return sum(
            line.qty_picked
            for line in picking.move_line_ids
            if line.package_id == pallet.package_id and line.barcode_scanned
        )

    def _choose_by_hand(self, screen, pallet):
        """Passer en saisie manuelle et choisir la palette dans son champ."""
        screen.manual_entry = True
        with Form(screen) as form:
            form.package_id = pallet.package_id
        self.assertEqual(screen.package_id, pallet.package_id, screen.message)
        self.assertEqual(screen.lot_id, self.lot, screen.message)

    def _confirm(self, screen, cartons):
        screen.product_qty = cartons
        return screen.action_confirm()

    def _counted(self, picking):
        """{palette : (scannée, cartons)} des lignes de la sortie."""
        return {
            line.package_id: (line.barcode_scanned, line.quantity)
            for line in picking.move_line_ids
        }

    def _assert_refused(self, picking, screen, result, before):
        self.assertFalse(result, "la palette choisie à la main ne sort pas")
        self.assertIn(CHOSEN_BY_HAND, screen.message)
        self.assertIn(screen.package_id.name, screen.message)
        self.assertEqual(self._counted(picking), before, "rien n'est écrit")

    def test_a_pallet_chosen_by_hand_is_not_taken(self):
        """Écran ouvert, palette P choisie à la main : la confirmation refuse,
        aucune ligne n'est comptée, et la sortie ne se valide pas."""
        self.assertTrue(self.picking_type_out.wms_scan_required)
        self.assertTrue(self.picking_type_out.company_id.wms_3pl)
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        # L'écran ouvert remet la réservation à zéro (``stock_barcodes``).
        before = self._counted(picking)
        self._choose_by_hand(screen, self.pallet_p)
        self._assert_refused(picking, screen, self._confirm(screen, 40), before)
        self.assertFalse(screen.wms_scan_count_success)
        with self.assertRaises(UserError):
            picking.button_validate()
        self.assertEqual(self.pallet_p.package_id.quant_ids.location_id, self.shelf)

    def test_a_scanned_whole_pallet_is_counted_at_its_scan(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        self.assertEqual(self._counted(picking)[self.pallet_p.package_id], (True, 40))
        self.assertTrue(screen.wms_scan_count_success)
        self.assertIn(self.pallet_p.package_id.name, screen.wms_scan_count_receipt)
        self.assertIn("40", screen.wms_scan_count_receipt)
        self.assertFalse(screen.package_id, "the native next card remains active")

    def _scan_code(self, screen, code):
        screen._barcode_scanned = code
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def test_a_repeated_pallet_scan_without_new_count_clears_success(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        self._scan_code(screen, self.pallet_p.package_id.name)
        self.assertEqual(self._scanned_qty(picking, self.pallet_p), 40)
        self.assertFalse(screen.wms_scan_count_success)
        self.assertFalse(screen.wms_scan_count_receipt)

    def test_manual_selection_after_count_clears_receipt(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        self.assertTrue(screen.wms_scan_count_receipt)
        self._choose_by_hand(screen, self.pallet_q)
        self.assertFalse(screen.wms_scan_count_success)
        self.assertFalse(screen.wms_scan_count_receipt)

    def test_reconciliation_invalidates_a_delayed_count_request(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        old_generation = screen.wms_scan_generation
        screen.barcode = self.pallet_p.package_id.name
        before = self._counted(picking)
        self.assertEqual(
            screen.wms_reconcile_count()["generation"], old_generation + 1
        )
        with self.assertRaises(UserError):
            screen.with_context(
                wms_scan_enforce_generation=old_generation
            ).dummy_on_barcode_scanned()
        with self.assertRaises(UserError):
            screen.with_context(
                wms_scan_enforce_generation=old_generation
            ).action_confirm()
        self.assertEqual(self._counted(picking), before)

    def test_delayed_save_cannot_change_the_intended_pallet_for_count(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        screen.wms_reconcile_count()
        generation = screen.wms_scan_generation
        before = self._counted(picking)
        screen.write(
            {"barcode": self.pallet_p.package_id.name, "wms_scan_intent": "read-p"}
        )
        # The old save reaches the same wizard after the newer read was saved.
        screen.write(
            {"barcode": self.pallet_q.package_id.name, "wms_scan_intent": "read-q"}
        )
        button = screen.with_context(
            wms_scan_enforce_generation=generation,
            wms_scan_enforce_intent="read-p",
        )
        with self.assertRaisesRegex(UserError, "The pallet changed"):
            button.dummy_on_barcode_scanned()
        with self.assertRaisesRegex(UserError, "The pallet changed"):
            button.action_confirm()
        self.assertEqual(self._counted(picking), before)

    def test_delayed_quantity_save_cannot_change_the_confirmed_amount(self):
        picking = self._partial_exit()
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        screen.wms_scan_intent = "same-pallet-read"
        screen.product_qty = 5
        generation = screen.wms_scan_generation
        before = self._counted(picking)
        # An earlier, larger quantity save reaches this same wizard last.
        screen.product_qty = 10
        button = screen.with_context(
            wms_scan_enforce_generation=generation,
            wms_scan_enforce_intent="same-pallet-read",
            wms_scan_enforce_quantity=5,
        )
        with self.assertRaisesRegex(UserError, "quantity changed"):
            button.action_confirm()
        self.assertEqual(self._counted(picking), before)

    def test_a_wrong_barcode_after_count_clears_success_without_counting(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        self._scan_code(screen, "UNKNOWN-PALLET-390")
        self.assertEqual(self._scanned_qty(picking, self.pallet_p), 40)
        self.assertFalse(self._scanned_qty(picking, self.pallet_q))
        self.assertFalse(screen.wms_scan_count_success)
        self.assertFalse(screen.wms_scan_count_receipt)
        self.assertIn(screen.message_type, ("more_match", "not_found"))

    def test_a_blank_scan_after_count_clears_success(self):
        """Spaces only: nothing is read, nothing counted, the green goes. A
        label QR detail line, read alone after its pallet line, keeps it."""
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        self._scan_code(screen, f"Lot: {self.lot.name}")
        self.assertTrue(screen.wms_scan_count_success)
        before = self._counted(picking)
        self._scan_code(screen, "   ")
        self.assertEqual(self._counted(picking), before)
        self.assertFalse(screen.wms_scan_count_success)
        self.assertFalse(screen.wms_scan_count_receipt)

    def test_a_count_on_the_candidate_picking_shows_success(self):
        """Screen without a picking, one candidate: the native confirm takes
        it, counts the scanned pallet, and the green follows that count."""
        picking = self._partial_exit()
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        screen.picking_id = False
        self.assertFalse(screen._wms_exit_pickings())
        self.assertTrue(self._confirm(screen, 10), screen.message)
        self.assertEqual(screen.picking_id, picking)
        self.assertEqual(self._scanned_qty(picking, self.pallet_p), 10)
        self.assertTrue(screen.wms_scan_count_success)

    def test_unlocking_the_picking_clears_success(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        self.assertTrue(screen.wms_scan_count_success)
        screen.action_unlock_picking()
        self.assertFalse(screen.picking_id, "the native unlock clears the picking")
        self.assertFalse(screen.wms_scan_count_success)
        self.assertEqual(self._scanned_qty(picking, self.pallet_p), 40)

    def test_a_scanned_partial_pallet_is_taken_with_its_quantity(self):
        picking = self._partial_exit()
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        self.assertFalse(screen.product_qty, "une palette entamée se saisit")
        self.assertFalse(self._scanned_qty(picking, self.pallet_p))
        self.assertFalse(screen.wms_scan_count_success)
        self.assertTrue(self._confirm(screen, 10), screen.message)
        self.assertEqual(self._scanned_qty(picking, self.pallet_p), 10)
        self.assertTrue(screen.wms_scan_count_success)
        self.assertIn(self.pallet_p.package_id.name, screen.wms_scan_count_receipt)
        self.assertIn("10", screen.wms_scan_count_receipt)

    def test_two_partial_counts_on_one_pallet_have_separate_receipts(self):
        picking = self._partial_exit()
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        self.assertTrue(self._confirm(screen, 10))
        self.assertIn("10", screen.wms_scan_count_receipt)
        self._scan(screen, self.pallet_p)
        self.assertTrue(self._confirm(screen, 5))
        self.assertEqual(self._scanned_qty(picking, self.pallet_p), 15)
        self.assertIn("5", screen.wms_scan_count_receipt)

    def test_another_pallet_chosen_after_a_scan_is_refused(self):
        """P scannée, et comptée entière, puis Q choisie à la main : le scan de
        P ne vaut pas pour Q."""
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        before = self._counted(picking)
        self._choose_by_hand(screen, self.pallet_q)
        self.assertFalse(
            screen.wms_scan_count_success,
            "selecting Q clears P's success before confirmation",
        )
        self._assert_refused(picking, screen, self._confirm(screen, 30), before)
        self.assertFalse(screen.wms_scan_count_success)

    def test_clear_buttons_remove_the_previous_count_feedback(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._scan_whole(screen, self.pallet_p)
        for action in ("action_clean_package", "action_clean_product", "action_clean_lot"):
            with self.subTest(action=action):
                self.assertTrue(screen.wms_scan_count_success)
                getattr(screen, action)()
                self.assertFalse(screen.wms_scan_count_success)
                screen.wms_scan_count_success = True

    def test_count_marker_is_linked_to_the_actual_band_and_stylesheet(self):
        for view_id in (
            "stock_barcodes.view_stock_barcodes_read_picking_form",
            "stock_barcodes_picking_batch.view_stock_barcodes_read_picking_batch_form",
        ):
            arch = etree.fromstring(
                self.env["wiz.stock.barcodes.read.picking"]
                .with_user(self.picker)
                .get_view(self.env.ref(view_id).id, "form")["arch"]
            )
            markers = arch.xpath(
                "//div[contains(@class, 'barcode-info')]"
                "/span[contains(@class, 'wms_scan_band_counted')]"
            )
            self.assertEqual(len(markers), 1)
            self.assertEqual(markers[0].get("invisible"), "not wms_scan_count_success")
            self.assertEqual(markers[0].get("data-icon"), "check_circle")
            # Saved with the screen: an onchange reset (blank scan) reaches it.
            self.assertTrue(
                arch.xpath("//field[@name='wms_scan_count_success'][@force_save='1']")
            )
            self.assertEqual(
                len(arch.xpath("//field[@name='wms_scan_count_receipt'][@force_save='1']")),
                1,
            )
            if view_id == "stock_barcodes.view_stock_barcodes_read_picking_form":
                self.assertTrue(arch.xpath("//field[@name='wms_scan_generation']"))
                self.assertTrue(arch.xpath("//field[@name='wms_scan_intent']"))
                for button in ("dummy_on_barcode_scanned", "action_confirm"):
                    self.assertTrue(
                        arch.xpath(
                            "//button[@name='%s'][contains(@context, "
                            "'wms_scan_enforce_generation')]" % button
                        )
                    )
                    self.assertTrue(
                        arch.xpath(
                            "//button[@name='%s'][contains(@context, "
                            "'wms_scan_enforce_intent')]" % button
                        )
                    )
        style = (
            Path(__file__).resolve().parents[1] / "static/src/scss/scan_screen.scss"
        ).read_text()
        self.assertIn(".wms_scan_band_counted", style)
        self.assertIn("$wms-scan-counted", style)

    def test_the_scanned_pallet_chosen_again_by_hand_is_taken(self):
        """P scannée, entamée, puis P choisie de nouveau à la main : c'est la
        palette lue, elle sort."""
        picking = self._partial_exit()
        screen = self._scan_screen(picking)
        self._scan(screen, self.pallet_p)
        self._choose_by_hand(screen, self.pallet_p)
        self.assertTrue(self._confirm(screen, 10), screen.message)
        self.assertEqual(self._scanned_qty(picking, self.pallet_p), 10)

    def test_plus_n_with_a_pallet_chosen_by_hand_refuses(self):
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        before = self._counted(picking)
        self._choose_by_hand(screen, self.pallet_p)
        todo = screen.todo_line_ids.filtered(
            lambda line: line.product_id == self.product and line.qty_done_rest > 0
        )
        self.assertEqual(len(todo), 1)
        with self.assertRaises(UserError) as refusal:
            todo.operation_quantities()
        self.assertEqual(refusal.exception.args[0], PLUS_N_REFUSAL)
        self.assertEqual(self._counted(picking), before)

    def test_a_pallet_chosen_by_hand_passes_on_an_unarmed_type(self):
        self.picking_type_out.wms_scan_required = False
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._choose_by_hand(screen, self.pallet_p)
        self.assertTrue(self._confirm(screen, 40), screen.message)
        self.assertEqual(self._counted(picking)[self.pallet_p.package_id], (True, 40))

    def test_a_pallet_chosen_by_hand_passes_outside_a_3pl_company(self):
        self.env.company.wms_3pl = False
        picking = self._outgoing_picking()
        screen = self._scan_screen(picking)
        self._choose_by_hand(screen, self.pallet_p)
        self.assertTrue(self._confirm(screen, 40), screen.message)
        self.assertEqual(self._counted(picking)[self.pallet_p.package_id], (True, 40))

    def _batch(self, pickings):
        """Un lot de transferts, scanné sur son écran (guide C.4). Le modèle du
        lot est dans ``stock`` : c'est le module de son écran de scan qui
        décide."""
        module = self.env["ir.module.module"]._get("stock_barcodes_picking_batch")
        if module.state != "installed":
            self.skipTest("stock_barcodes_picking_batch n'est pas installé")
        return self.env["stock.picking.batch"].create(
            {"picking_ids": [Command.set(pickings.ids)]}
        )

    def _batch_screen(self, batch):
        screen = self._screen(batch.with_user(self.picker).action_barcode_scan())
        self.assertFalse(screen.picking_id)
        return screen

    def test_a_batch_screen_refuses_a_pallet_chosen_by_hand(self):
        """L'écran d'un lot de transferts n'a pas de bon : il suit les sorties
        de son lot."""
        picking = self._outgoing_picking()
        screen = self._batch_screen(self._batch(picking))
        before = self._counted(picking)
        self._choose_by_hand(screen, self.pallet_p)
        self._assert_refused(picking, screen, self._confirm(screen, 40), before)

    def test_an_unlocked_batch_screen_refuses_a_pallet_chosen_by_hand(self):
        """Lot déverrouillé sur l'écran (punaise) : la confirmation reprend le
        seul lot candidat, et la palette choisie à la main n'y passe pas
        (relecture du 31 octobre 2026)."""
        picking = self._outgoing_picking()
        screen = self._batch_screen(self._batch(picking))
        screen.candidate_picking_batch_ids.with_context(
            wiz_barcode_id=screen.id
        ).action_unlock_picking_batch()
        self.assertFalse(screen.picking_batch_id)
        before = self._counted(picking)
        self._choose_by_hand(screen, self.pallet_p)
        # La garde voit le lot candidat avant que le module des lots le
        # reprenne : sa vérification peut passer après celle-ci (registre
        # chargé pendant son installation).
        self.assertFalse(screen.picking_batch_id)
        self.assertEqual(screen._wms_exit_pickings(), picking)
        self._assert_refused(picking, screen, self._confirm(screen, 40), before)

    def test_plus_n_on_a_mixed_batch_counts_no_pallet_chosen_by_hand(self):
        """Un responsable passe sur un type interne un bon déjà dans le lot de
        la sortie armée : Odoo ne revérifie le lot qu'à l'ajout d'un bon.
        « + N » juge alors comme la confirmation, sur tous les bons du lot : la
        palette du bon interne, choisie à la main, n'est comptée sur aucune
        ligne (relecture du 31 octobre 2026)."""
        picking = self._outgoing_picking()
        pallet_r = self._make_owned_pallet(20, "R20")
        internal = self._exit(20)
        self.assertEqual(internal.move_line_ids.package_id, pallet_r.package_id)
        batch = self._batch(picking | internal)
        internal.picking_type_id = self.picking_type_out.warehouse_id.int_type_id
        self.assertFalse(internal.picking_type_id.wms_scan_required)
        screen = self._batch_screen(batch)
        before = self._counted(picking | internal)
        self._choose_by_hand(screen, pallet_r)
        todo = screen.todo_line_ids.filtered(
            lambda line: internal
            in (line.stock_move_ids | line.line_ids.move_id).picking_id
        )
        self.assertEqual(len(todo), 1)
        with self.assertRaises(UserError) as refusal:
            todo.operation_quantities()
        self.assertEqual(refusal.exception.args[0], PLUS_N_REFUSAL)
        self.assertEqual(self._counted(picking | internal), before)

    def test_an_unlocked_batch_card_cannot_unreserve_an_unscanned_exit(self):
        """Lot déverrouillé : l'écran n'a ni bon ni lot. Une carte « terminée »
        en attente sur un mouvement d'un bon candidat supprimerait ses lignes
        réservées non scannées : la suppression le refuse à l'utilisateur du
        stock, quel que soit l'écran (relecture 9, décision du lead du
        04/11/2026)."""
        picking = self._outgoing_picking()
        screen = self._batch_screen(self._batch(picking))
        screen.candidate_picking_batch_ids.with_context(
            wiz_barcode_id=screen.id
        ).action_unlock_picking_batch()
        self.assertFalse(screen.picking_batch_id)
        lines = picking.move_line_ids
        self.assertTrue(lines)
        card = (
            self.env["wiz.stock.barcodes.read.todo"]
            .with_user(self.picker)
            .create({"wiz_barcode_id": screen.id, "stock_move_ids": picking.move_ids.ids})
        )
        # La carte peut être refusée dès la garde de son écran (AccessError) ;
        # la suppression, elle, refuse quel que soit l'écran (UserError).
        with self.assertRaises((AccessError, UserError)):
            card.with_context(barcode_backorder_action="pending").action_todo_next()
        self.env.invalidate_all()
        self.assertEqual(picking.move_line_ids, lines)
        with self.assertRaisesRegex(UserError, "stock manager"):
            with_scan_mark_guard(lines.with_user(self.picker)).unlink()
        self.env.invalidate_all()
        self.assertEqual(picking.move_line_ids, lines)

    def _office_picked_q(self, picking):
        """Q prise au bureau, sans scan : sa ligne a des cartons, pas de marque."""
        line = picking.move_line_ids.filtered(
            lambda ml: ml.package_id == self.pallet_q.package_id
        )
        line.qty_picked = line.quantity
        self.assertFalse(line.barcode_scanned)
        self.assertNotEqual(line.barcode_scan_state, "done_forced")
        return line

    def _force_with_p(self, user):
        """P scannée sur l'écran de ``user``, Q prise au bureau, puis « Forcer »."""
        picking = self._partial_exit()
        action = picking.with_user(user).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(user)
            .browse(action["res_id"])
        )
        q_line = self._office_picked_q(picking)
        self._scan(screen, self.pallet_p)
        screen.product_qty = 10
        return picking, screen, q_line

    def test_force_is_refused_to_a_stock_user_on_an_armed_exit(self):
        """« Forcer » suit la règle de « terminée » : sur une sortie armée,
        l'utilisateur du stock ne finit pas sans scan la ligne de Q, et rien
        n'est écrit (décision du lead du 04/11/2026)."""
        picking, screen, q_line = self._force_with_p(self.picker)
        before = picking.message_ids
        with self.assertRaisesRegex(UserError, "stock manager"):
            screen.action_force_done()
        self.env.invalidate_all()
        self.assertNotEqual(q_line.barcode_scan_state, "done_forced")
        self.assertFalse(self._scanned_qty(picking, self.pallet_p))
        self.assertEqual(picking.message_ids, before)

    def test_force_without_a_read_pallet_is_for_the_manager(self):
        """« Forcer » sans palette lue d'un code, l'article et la quantité
        saisis : sur une sortie armée, la ligne qu'il finit ne serait pas
        scannée ; au responsable seul, rien n'est écrit pour le cariste
        (relecture 19, décision du lead du 04/11/2026)."""
        self._force_unread_pallet_is_refused(unlocked=False)

    def test_force_on_an_unlocked_screen_is_for_the_manager(self):
        """Écran sans bon, un seul bon candidat : OCA le prend pendant la
        confirmation de « Forcer », qui est jugée sur lui (relecture 23,
        décision du lead du 04/11/2026)."""
        self._force_unread_pallet_is_refused(unlocked=True)

    def _force_unread_pallet_is_refused(self, unlocked):
        picking = self._partial_exit()
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        screen.product_id = picking.move_ids.product_id[:1]
        screen.location_id = picking.move_line_ids[:1].location_id
        screen.lot_id = self.lot
        screen.product_qty = 10
        self.assertFalse(screen.package_id)
        # Les conditions de l'écran passent : le refus vient de « Forcer ».
        self.assertTrue(
            screen.with_context(force_create_move=True).check_done_conditions(),
            screen.message,
        )
        if unlocked:
            # Après les conditions, qui prennent le bon candidat (OCA) : c'est
            # la confirmation de « Forcer » qui doit le reprendre.
            screen.picking_id = False
        lines = picking.move_line_ids
        before = picking.message_ids
        with self.assertRaisesRegex(UserError, "stock manager"):
            screen.action_force_done()
        self.env.invalidate_all()
        self.assertEqual(picking.move_line_ids, lines)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        self.assertEqual(picking.message_ids, before)

    def test_force_without_a_read_pallet_over_a_mark_taken_unarmed(self):
        """Lignes marquées « scannées » pendant que le type n'était pas armé,
        puis le type armé : « Forcer » sans palette lue reste au responsable,
        la marque prise hors de la règle armée n'en dispense pas (relecture
        codex de la tâche 462)."""
        picking = self._partial_exit()
        picking_type = picking.picking_type_id
        picking_type.sudo().wms_scan_required = False
        picking.move_line_ids.sudo().barcode_scanned = True
        picking_type.sudo().wms_scan_required = True
        self.assertFalse(picking.move_line_ids.wms_mark_picking_id)
        action = picking.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        screen.product_id = picking.move_ids.product_id[:1]
        screen.location_id = picking.move_line_ids[:1].location_id
        screen.lot_id = self.lot
        screen.product_qty = 10
        self.assertFalse(screen.package_id)
        with self.assertRaisesRegex(UserError, "stock manager"):
            screen.action_force_done()
        self.env.invalidate_all()
        self.assertFalse(picking.move_line_ids.wms_mark_picking_id)

    def test_a_caught_force_refusal_keeps_no_scan(self):
        """Un appelant serveur qui attrape le refus de « Forcer » ne garde pas
        le scan de P : ``assertRaises`` ouvre son propre point de sauvegarde,
        d'où un ``try`` nu (relecture 9, décision du lead du 04/11/2026)."""
        picking, screen, q_line = self._force_with_p(self.picker)
        refused = False
        try:
            screen.action_force_done()
        except UserError as error:
            refused = "stock manager" in str(error)
        self.assertTrue(refused, "« Forcer » passed for a stock user on an armed exit")
        self.env.invalidate_all()
        self.assertFalse(self._scanned_qty(picking, self.pallet_p))
        self.assertNotEqual(q_line.barcode_scan_state, "done_forced")

    def test_force_by_a_stock_manager_is_noted_on_the_exit(self):
        manager = self.env["res.users"].create(
            {
                "name": "Responsable 390",
                "login": "responsable.390",
                "group_ids": [
                    Command.set(
                        [
                            self.env.ref("stock.group_stock_manager").id,
                            self.env.ref("stock.group_tracking_lot").id,
                            self.env.ref("stock.group_production_lot").id,
                        ]
                    )
                ],
            }
        )
        self.assertTrue(manager.has_group("stock.group_stock_manager"))
        picking, screen, q_line = self._force_with_p(manager)
        before = picking.message_ids
        self.assertTrue(screen.action_force_done(), screen.message)
        self.assertEqual(q_line.barcode_scan_state, "done_forced")
        trace = picking.message_ids - before
        self.assertEqual(len(trace), 1)
        self.assertIn("Responsable 390", trace.body)
        self.assertIn(self.pallet_q.package_id.name, trace.body)
