# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Lot de transferts : la palette scannée est jugée sur son propre bon
(tâche 534).

L'écran d'un lot de transferts (``stock_barcodes_picking_batch``) n'a pas de
bon : ses bons sont ceux du lot. La proposition de la palette entière, son
comptage au scan, l'écran qui suit la palette rangée sur une autre position et
le motif d'échange de palette ne lisaient que le bon de l'écran, vide : rien
de cela n'avait lieu sur un lot. Le changement de carte de la tâche 532 jugeait
le scan bloquant sur tous les bons du lot, et non sur celui de la carte.
"""

from datetime import date

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.fields import Command
from odoo.tests import Form, tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

BATCH_FORM = "stock_barcodes_picking_batch.view_stock_barcodes_read_picking_batch_form"


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestBatchOwnPicking(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier Lot",
                "login": "magasinier.lot.534",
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
        cls.product_x = cls._make_product("Article Lot X", "PLX-534")
        cls.product_y = cls._make_product("Article Lot Y", "PLY-534")
        cls.packages = {}
        for product, name in (
            (cls.product_x, "LX1"),
            (cls.product_x, "LX2"),
            (cls.product_y, "LY1"),
        ):
            pallet = cls._make_pallet(
                product, 10, owner=cls.alpha, expiry_date=date(2027, 5, 1), name=name
            )
            pallet.package_id.quant_ids.owner_id = cls.alpha
            cls.packages[name] = pallet.package_id

    def _delivery(self, product, cartons, client=None, source=None, assign=True):
        client = client or self.alpha
        source = source or self.stock
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": source.id,
                "location_dest_id": self.customer_loc.id,
                "partner_id": client.id,
                "owner_id": client.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "product_uom_qty": cartons,
                            "uom_id": product.uom_id.id,
                            "location_id": source.id,
                            "location_dest_id": self.customer_loc.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        if assign:
            picking.action_assign()
        return picking

    def _batch_screen(self, pickings):
        batch = self.env["stock.picking.batch"].create(
            {"picking_ids": [Command.set(pickings.ids)]}
        )
        action = batch.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self.assertFalse(screen.picking_id)
        self.assertEqual(screen.picking_batch_id, batch)
        self.assertEqual(screen.option_group_id.barcode_guided_mode, "guided")
        return screen

    def _card_of(self, screen, picking):
        card = screen.todo_line_ids.filtered(
            lambda todo: picking
            in (todo.stock_move_ids | todo.line_ids.move_id).picking_id
        )
        self.assertEqual(len(card), 1)
        return card

    def _on_card_of(self, screen, picking):
        screen.determine_todo_action(forced_todo_line=self._card_of(screen, picking))
        self.assertIn(
            picking,
            (screen.todo_line_id.stock_move_ids | screen.todo_line_id.line_ids.move_id)
            .picking_id,
        )

    def _scan(self, screen, package):
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _picked(self, pickings, package):
        lines = pickings.move_line_ids.filtered(lambda ml: ml.package_id == package)
        return sum(lines.mapped("qty_picked"))

    def _moved_to_another_position(self, package):
        position = self.env["stock.location"].create(
            {"name": "Position du lot sans code-barres", "location_id": self.shelf.id}
        )
        package.quant_ids.sudo().write({"location_id": position.id})
        return position

    def test_whole_pallet_of_the_second_delivery_is_counted_at_the_scan(self):
        """Comme sur une sortie seule : la palette entière que réserve le
        second bon du lot se compte au scan, sur sa ligne."""
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_y, 10)
        package = self.packages["LY1"]
        self.assertEqual(second.move_line_ids.package_id, package)
        screen = self._batch_screen(first | second)
        self._on_card_of(screen, first)
        self._scan(screen, package)
        self.assertEqual(self._picked(second, package), 10, screen.message)
        line = second.move_line_ids.filtered(lambda ml: ml.package_id == package)
        self.assertTrue(line.barcode_scanned)
        self.assertFalse(self._picked(first, package))

    def test_whole_pallet_of_the_current_card_is_counted_at_the_scan(self):
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_y, 10)
        package = self.packages["LY1"]
        screen = self._batch_screen(first | second)
        self._on_card_of(screen, second)
        self._scan(screen, package)
        self.assertEqual(self._picked(second, package), 10, screen.message)

    def test_pallet_of_a_delivery_stored_elsewhere_is_followed(self):
        """La palette réservée d'un bon du lot, rangée sur une autre position
        sans code-barres : l'écran la suit, comme sur une sortie seule."""
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_y, 10)
        package = self.packages["LY1"]
        position = self._moved_to_another_position(package)
        screen = self._batch_screen(first | second)
        self._on_card_of(screen, second)
        self.assertNotEqual(screen.location_id, position)
        self._scan(screen, package)
        self.assertEqual(screen.location_id, position, screen.message)
        self.assertEqual(screen.package_id, package, screen.message)

    def test_free_pallet_swapped_requires_the_reason(self):
        """Une palette libre de l'article, prise à la place de la réservée :
        le motif est exigé à la confirmation, comme sur une sortie seule, et
        reste sur la ligne avec la palette remplacée."""
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_y, 10)
        reserved = first.move_line_ids.package_id
        self.assertEqual(len(reserved), 1)
        free = (self.packages["LX1"] | self.packages["LX2"]) - reserved
        screen = self._batch_screen(first | second)
        self._on_card_of(screen, first)
        self._scan(screen, free)
        self.assertEqual(screen.package_id, free, screen.message)
        self.assertTrue(screen.wms_swap_required, screen.message)
        self.assertEqual(screen.wms_swap_reserved_package_ids, reserved)
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        self.assertIn("enter the reason for the change", screen.message or "")
        self.assertNotIn(free, (first | second).move_line_ids.package_id)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        line = first.move_line_ids.filtered(lambda ml: ml.package_id == free)
        self.assertEqual(line.qty_picked, 10)
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)
        self.assertEqual(line.wms_swap_reason, "Palette réservée inaccessible")

    def test_the_batch_form_takes_the_swap_reason(self):
        """L'écran d'un lot porte l'alerte et le champ du motif, ouvert quand
        le motif est exigé : le motif saisi dans sa vue s'enregistre, et la
        confirmation passe."""
        view = BATCH_FORM
        arch = etree.fromstring(
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .get_view(self.env.ref(view).id, "form")["arch"]
        )
        for name in ("wms_swap_required", "wms_swap_reason", "wms_proposed_qty"):
            self.assertEqual(len(arch.xpath(f"//field[@name='{name}']")), 1, name)
        alert = arch.xpath("//div[contains(@class, 'wms_swap_alert')]")
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert[0].get("invisible"), "not wms_swap_required")
        reason = alert[0].xpath(".//field[@name='wms_swap_reason']")[0]
        self.assertFalse(reason.get("readonly"))
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_y, 10)
        reserved = first.move_line_ids.package_id
        free = (self.packages["LX1"] | self.packages["LX2"]) - reserved
        screen = self._batch_screen(first | second)
        self._on_card_of(screen, first)
        self._scan(screen, free)
        self.assertTrue(screen.wms_swap_required, screen.message)
        form = Form(screen, view=view)
        self.assertTrue(form.wms_swap_required)
        form.wms_swap_reason = "Palette réservée inaccessible"
        form.product_qty = 10
        form.save()
        self.assertEqual(screen.wms_swap_reason, "Palette réservée inaccessible")
        self.assertTrue(screen.action_confirm(), screen.message)
        line = first.move_line_ids.filtered(lambda ml: ml.package_id == free)
        self.assertEqual(line.wms_swap_reason, "Palette réservée inaccessible")
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)

    def test_the_batch_form_band_carries_the_refusal_marker(self):
        """Un refus passe la bande d'un lot au rouge comme sur l'écran d'un
        bon (tâche 559) : le repère de la tâche 542 suit le message de la
        bande, rendu seulement sur un refus ; l'écran du lot ne prend ni la
        mise en page dense ni la bande violette de l'écran d'un bon."""
        arch = etree.fromstring(
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .get_view(self.env.ref(BATCH_FORM).id, "form")["arch"]
        )
        bands = arch.xpath("//div[contains(concat(' ', @class, ' '), ' barcode-info ')]")
        self.assertEqual(len(bands), 1)
        markers = bands[0].xpath("*[contains(@class, 'wms_scan_band_refusal')]")
        self.assertEqual(len(markers), 1)
        self.assertEqual(
            markers[0].get("invisible"),
            "message_type not in ('more_match', 'not_found')",
        )
        previous = markers[0].getprevious()
        self.assertEqual((previous.tag, previous.get("name")), ("field", "message"))
        self.assertNotIn("wms_scan_dense", (arch.get("class") or "").split())
        self.assertNotIn("wms_scan_band", (bands[0].get("class") or "").split())

    def test_pallet_of_another_client_is_refused_as_on_a_single_exit(self):
        """Ségrégation 3PL : la palette d'un autre client est refusée dès le
        scan, avec le message d'une sortie seule, et rien n'en reste."""
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_y, 10)
        single = self._delivery(self.product_x, 10)
        gamma = self._make_pallet(
            self.product_x, 10, owner=self.gamma, expiry_date=date(2027, 5, 1), name="LG1"
        ).package_id
        gamma.quant_ids.owner_id = self.gamma
        action = single.with_user(self.picker).action_barcode_scan()
        single_screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self._scan(single_screen, gamma)
        self.assertIn("cannot be taken, whatever the reason", single_screen.message)
        screen = self._batch_screen(first | second)
        self._on_card_of(screen, first)
        self._scan(screen, gamma)
        self.assertEqual(screen.message, single_screen.message)
        self.assertEqual(screen.message_type, "more_match")
        self.assertFalse(screen.package_id)
        self.assertFalse(screen.wms_swap_required)
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        self.assertNotIn(gamma, (first | second).move_line_ids.package_id)

    def test_pallet_of_another_client_refused_on_a_card_of_two_deliveries(self):
        """Deux sorties du même client, du même article, au même emplacement
        source : leur carte porte les deux bons, et aucun bon seul ne juge une
        palette libre. La palette d'un autre client y est refusée quand même,
        avec le message d'une sortie seule (relecture de la tâche 534)."""
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_x, 10)
        self.assertEqual(
            (first | second).move_line_ids.package_id,
            self.packages["LX1"] | self.packages["LX2"],
        )
        single = self._delivery(self.product_x, 10)
        gamma = self._make_pallet(
            self.product_x, 10, owner=self.gamma, expiry_date=date(2027, 5, 1), name="LG2"
        ).package_id
        gamma.quant_ids.owner_id = self.gamma
        action = single.with_user(self.picker).action_barcode_scan()
        single_screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self._scan(single_screen, gamma)
        self.assertIn("cannot be taken, whatever the reason", single_screen.message)
        screen = self._batch_screen(first | second)
        card = screen.todo_line_id
        self.assertEqual(
            (card.stock_move_ids | card.line_ids.move_id).picking_id, first | second
        )
        self._scan(screen, gamma)
        self.assertEqual(screen.message, single_screen.message)
        self.assertEqual(screen.message_type, "more_match")
        self.assertFalse(screen.package_id)
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        self.assertNotIn(gamma, (first | second).move_line_ids.package_id)

    def _shared_card_screen(self, first_client, second_client):
        """Deux sorties de l'article X au même emplacement source, l'une
        réservée sur une palette du premier client, l'autre sur une palette du
        second : une seule carte porte les deux bons. Une palette libre
        d'Alpha reste à scanner."""
        if self.gamma in (first_client | second_client):
            self._make_pallet(
                self.product_x, 10, owner=self.gamma, expiry_date=date(2027, 5, 1),
                name="LG9",
            ).package_id.quant_ids.owner_id = self.gamma
        first = self._delivery(self.product_x, 10, client=first_client)
        second = self._delivery(self.product_x, 10, client=second_client)
        self.assertTrue(first.move_line_ids and second.move_line_ids)
        free = (self.packages["LX1"] | self.packages["LX2"]) - (
            first | second
        ).move_line_ids.package_id
        self.assertEqual(len(free), 1)
        screen = self._batch_screen(first | second)
        card = screen.todo_line_id
        self.assertEqual(
            (card.stock_move_ids | card.line_ids.move_id).picking_id, first | second
        )
        return first, second, free, screen

    def test_pallet_of_a_client_not_counted_on_another_client_delivery(self):
        """Relecture de la tâche 534 (M2) : la carte porte la sortie de Gamma
        puis celle d'Alpha ; la palette libre d'Alpha, admise au scan, irait à
        la première, celle de Gamma. Elle est refusée et rien n'est pris."""
        gamma_out, alpha_out, free, screen = self._shared_card_screen(
            self.gamma, self.alpha
        )
        self._scan(screen, free)
        self.assertEqual(screen.package_id, free, screen.message)
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        self.assertIn("cannot be taken, whatever the reason", screen.message or "")
        self.assertIn(self.gamma.display_name, screen.message)
        self.assertEqual(screen.message_type, "more_match")
        self.assertFalse(screen.package_id)
        self.assertNotIn(free, (gamma_out | alpha_out).move_line_ids.package_id)

    def _assert_no_swap_record(self, pickings):
        """Aucune ligne des bons ne porte de motif ni de palette remplacée, et
        aucun bon ne liste d'échange de palette."""
        lines = pickings.move_line_ids
        self.assertFalse(any(lines.mapped("wms_swap_reason")))
        self.assertFalse(lines.wms_swap_replaced_package_id)
        self.assertFalse(lines.wms_swap_user_id)
        self.assertFalse(pickings.wms_pallet_swap_line_ids)

    def test_pallet_of_a_client_counted_on_its_delivery(self):
        """La même carte, la sortie d'Alpha en premier : la palette d'Alpha va
        à la sortie d'Alpha et se compte, sans motif demandé ni échange
        enregistré (guide du client, C.4)."""
        alpha_out, gamma_out, free, screen = self._shared_card_screen(
            self.alpha, self.gamma
        )
        self._scan(screen, free)
        self.assertEqual(screen.package_id, free, screen.message)
        self.assertFalse(screen.wms_swap_required, screen.message)
        self.assertFalse(screen.wms_swap_reserved_package_ids)
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(self._picked(alpha_out, free), 10)
        self.assertFalse(self._picked(gamma_out, free))
        self._assert_no_swap_record(alpha_out | gamma_out)

    def test_free_pallet_on_a_card_of_two_deliveries_of_one_client_taken_without_reason(
        self,
    ):
        """Deux sorties d'Alpha, du même article, au même emplacement source :
        une seule carte porte les deux bons, chacun sur sa palette réservée.
        Une palette libre d'Alpha, prise à la place d'une réservée, se compte
        sans motif demandé ni échange enregistré.

        Limite acceptée, non un comportement voulu : aucun bon seul ne porte la
        carte, donc rien ne juge la palette libre comme un échange (relecture 2
        de la tâche 536, point MEDIUM, acceptée par le pilote ; écrite au guide
        du client, section C.4). Ce test fige le comportement d'aujourd'hui : s'il
        change, le guide change avec lui."""
        extra = self._make_pallet(
            self.product_x, 10, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="LX5",
        ).package_id
        extra.quant_ids.owner_id = self.alpha
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_x, 10)
        pickings = first | second
        reserved = pickings.move_line_ids.package_id
        self.assertEqual(len(reserved), 2)
        free = (self.packages["LX1"] | self.packages["LX2"] | extra) - reserved
        self.assertEqual(len(free), 1)
        screen = self._batch_screen(pickings)
        card = screen.todo_line_id
        self.assertEqual(
            (card.stock_move_ids | card.line_ids.move_id).picking_id, pickings
        )
        self._scan(screen, free)
        self.assertEqual(screen.package_id, free, screen.message)
        self.assertFalse(screen.wms_swap_required, screen.message)
        self.assertFalse(screen.wms_swap_reserved_package_ids)
        self.assertFalse(screen.wms_swap_reason)
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertNotEqual(screen.message_type, "more_match", screen.message)
        counted = pickings.move_line_ids.filtered(
            lambda ml: ml.package_id == free and ml.qty_picked
        )
        # Comptée sur la première sortie de la carte ; la seconde n'en prend
        # rien.
        self.assertEqual(len(counted), 1, screen.message)
        self.assertEqual(counted.qty_picked, 10)
        self.assertEqual(counted.picking_id, first)
        self.assertFalse(self._picked(second, free))
        self._assert_no_swap_record(pickings)

    def _two_cards_of_x(self):
        """Deux sorties d'Alpha de l'article X, l'une depuis le stock, l'autre
        depuis l'allée : chacune sa carte et sa palette réservée. Rend aussi
        la sortie dont OCA remplit la ligne en premier."""
        from_stock = self._delivery(self.product_x, 10)
        from_shelf = self._delivery(self.product_x, 10, source=self.shelf)
        self.assertEqual(len((from_stock | from_shelf).move_line_ids.package_id), 2)
        screen = self._batch_screen(from_stock | from_shelf)
        cards = screen.todo_line_ids.filtered(
            lambda todo: todo.product_id == self.product_x
        )
        self.assertEqual(len(cards), 2)
        filled_first = cards.line_ids.filtered(
            lambda line: line.barcode_scan_state == "pending"
        )[:1].picking_id
        return from_stock | from_shelf, filled_first, screen

    def test_reserved_pallet_scanned_on_its_own_card_is_counted_there(self):
        """La palette réservée de la sortie qu'OCA ne remplit pas en premier,
        scannée sur sa propre carte, se compte sur sa ligne, sans refus."""
        pickings, filled_first, screen = self._two_cards_of_x()
        owner = pickings - filled_first
        package = owner.move_line_ids.package_id
        self.assertEqual(len(package), 1)
        self._on_card_of(screen, owner)
        self._scan(screen, package)
        if screen.package_id:
            screen.product_qty = 10
            self.assertTrue(screen.action_confirm(), screen.message)
        self.assertNotEqual(screen.message_type, "more_match", screen.message)
        line = owner.move_line_ids.filtered(lambda ml: ml.package_id == package)
        self.assertEqual(line.qty_picked, 10, screen.message)
        self.assertTrue(line.barcode_scanned)
        self.assertFalse(self._picked(filled_first, package))

    def test_accepted_swap_recorded_only_on_the_counted_line(self):
        """Un échange accepté : le motif et la palette remplacée ne vont que
        sur la ligne qui compte les cartons, jamais sur la ligne vide qu'OCA
        pose sur l'autre sortie de l'article."""
        extra = self._make_pallet(
            self.product_x, 10, owner=self.alpha, expiry_date=date(2027, 5, 1),
            name="LX4",
        ).package_id
        extra.quant_ids.owner_id = self.alpha
        pickings, judged, screen = self._two_cards_of_x()
        other = pickings - judged
        free = (self.packages["LX1"] | self.packages["LX2"] | extra) - (
            pickings.move_line_ids.package_id
        )
        self.assertEqual(len(free), 1)
        self._on_card_of(screen, judged)
        self._scan(screen, free)
        self.assertTrue(screen.wms_swap_required, screen.message)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        counted = judged.move_line_ids.filtered(lambda ml: ml.package_id == free)
        self.assertEqual(counted.qty_picked, 10)
        self.assertEqual(counted.wms_swap_reason, "Palette réservée inaccessible")
        empty = other.move_line_ids.filtered(lambda ml: ml.package_id == free)
        self.assertFalse(sum(empty.mapped("qty_picked")))
        self.assertFalse(any(empty.mapped("wms_swap_reason")))
        self.assertFalse(empty.wms_swap_replaced_package_id)

    def _remainder_screen(self):
        """Une palette de dix cartons, dont la sortie A (six cartons, depuis
        le stock) prend six, scannée et comptée sur sa carte. La sortie B, de
        quatre cartons, depuis l'allée, sans réservation, a sa carte à part."""
        delivery_a = self._delivery(self.product_x, 6)
        # Sans réservation à la confirmation, B n'en a aucune.
        self.picking_type_out.reservation_method = "manual"
        later = self._delivery(self.product_x, 4, source=self.shelf, assign=False)
        self.assertFalse(later.move_line_ids)
        package = delivery_a.move_line_ids.package_id
        self.assertEqual(len(package), 1)
        self.assertNotIn(package, later.move_line_ids.package_id)
        screen = self._batch_screen(delivery_a | later)
        self._on_card_of(screen, delivery_a)
        self._scan(screen, package)
        if screen.package_id:
            screen.product_qty = 6
            self.assertTrue(screen.action_confirm(), screen.message)
        self.assertEqual(self._picked(delivery_a, package), 6, screen.message)
        return delivery_a, later, package, screen

    def test_pallet_remainder_counted_on_another_delivery(self):
        """Relecture 6 de la tâche 534 : six cartons d'une palette de dix pris
        pour A, le reste se donne à B, qui n'a pas de palette réservée de
        l'article : quatre cartons comptés sur B, sans refus."""
        delivery_a, later, package, screen = self._remainder_screen()
        self._on_card_of(screen, later)
        self._scan(screen, package)
        self.assertEqual(screen.package_id, package, screen.message)
        self.assertFalse(screen.wms_swap_required, screen.message)
        screen.product_qty = 4
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertNotEqual(screen.message_type, "more_match", screen.message)
        self.assertEqual(self._picked(later, package), 4)
        self.assertEqual(self._picked(delivery_a, package), 6)

    def test_pallet_counted_whole_is_not_counted_again_on_another_delivery(self):
        """Tâche 536 : une palette comptée entière pour une sortie du lot, lue
        de nouveau, ne se compte sur aucune autre sortie du lot ; le refus nomme
        la sortie déjà servie, et rien de plus n'est pris."""
        first = self._delivery(self.product_x, 10)
        # La seconde sortie, sans réservation, a sa carte à part : rien ne la
        # lie à une palette (relecture 7 de la tâche 534).
        self.picking_type_out.reservation_method = "manual"
        second = self._delivery(self.product_x, 10, source=self.shelf, assign=False)
        self.assertFalse(second.move_line_ids)
        package = first.move_line_ids.package_id
        self.assertEqual(len(package), 1)
        screen = self._batch_screen(first | second)
        self._on_card_of(screen, first)
        self._scan(screen, package)
        self.assertEqual(self._picked(first, package), 10, screen.message)
        self._on_card_of(screen, second)
        self._scan(screen, package)
        state = (screen.message, screen.package_id.name)
        if screen.package_id:
            screen.product_qty = 10
            screen.action_confirm()
        self.assertEqual(
            self._picked(first | second, package), 10, (state, screen.message)
        )
        self.assertFalse(self._picked(second, package))
        self.assertIn(first.name, screen.message or "")
        self.assertIn(package.name, screen.message or "")
        self.assertEqual(screen.message_type, "more_match")
        self.assertFalse(screen.package_id)

    def test_pallet_over_count_refused_on_every_write(self):
        """L'invariant tient à la ligne de mouvement, quel que soit le chemin :
        une ligne qui compterait encore la palette, sur une autre sortie, est
        refusée en nommant la sortie servie. Une contrainte : la transaction de
        l'appelant, ici le point de sauvegarde d'``assertRaises``, défait
        l'écriture refusée."""
        first = self._delivery(self.product_x, 10)
        second = self._delivery(self.product_x, 10)
        package = first.move_line_ids.package_id
        line = first.move_line_ids
        line.with_user(self.picker).qty_picked = 10
        self.assertEqual(line.qty_picked, 10)
        values = {
            "move_id": second.move_ids.id,
            "picking_id": second.id,
            "product_id": self.product_x.id,
            "uom_id": self.product_x.uom_id.id,
            "location_id": package.location_id.id,
            "location_dest_id": self.customer_loc.id,
            "package_id": package.id,
            "lot_id": package.quant_ids.lot_id.id,
            "quantity": 0,
            # Sans ``picked``, la ligne prend celui de son mouvement, faux, qui
            # remet sa quantité prise à zéro.
            "picked": True,
            "qty_picked": 1,
        }
        with self.assertRaises(ValidationError) as caught:
            self.env["stock.move.line"].with_user(self.picker).create(values)
        self.assertIn(first.name, str(caught.exception))
        self.assertIn(package.name, str(caught.exception))
        self.assertFalse(self._picked(second, package))
        # La même sortie ne compte pas non plus au-delà de la palette.
        with self.assertRaises(ValidationError):
            line.with_user(self.picker).qty_picked = 11
        self.assertEqual(line.qty_picked, 10)
        # Une ligne qui compte une autre palette, passée sur celle-ci.
        other = second.move_line_ids.package_id
        self.assertEqual(len(other), 1)
        self.assertNotEqual(other, package)
        moved = (
            self.env["stock.move.line"]
            .with_user(self.picker)
            .create(dict(values, package_id=other.id, lot_id=other.quant_ids.lot_id.id))
        )
        self.assertEqual(moved.qty_picked, 1)
        with self.assertRaises(ValidationError) as caught:
            moved.write({"package_id": package.id, "lot_id": line.lot_id.id})
        self.assertIn(first.name, str(caught.exception))
        self.assertEqual(moved.package_id, other)
        moved.unlink()
        # Le reste d'une palette se compte encore, jusqu'à ce qu'elle contient.
        line.with_user(self.picker).qty_picked = 6
        made = (
            self.env["stock.move.line"]
            .with_user(self.picker)
            .create(dict(values, qty_picked=4))
        )
        self.assertEqual(made.qty_picked, 4)

    def test_pallet_partly_delivered_counts_only_its_stock_left(self):
        """Relecture 1 de la tâche 536 : une palette dont six cartons sur dix
        sont chez le client, dans son colis. Ces quants hors de l'entrepôt ne
        comptent pas : une nouvelle sortie n'en prend que les quatre restés en
        stock. Odoo 20 refuse de valider un transfert qui laisse un colis en
        deux emplacements (``stock.move._action_done``) : l'état se pose ici
        sur les quants, comme le ferait une correction de stock."""
        package = self.packages["LX1"]
        quant = package.quant_ids
        self.assertEqual(quant.quantity, 10)
        quants = self.env["stock.quant"].sudo()
        for location, qty in ((quant.location_id, -6), (self.customer_loc, 6)):
            quants._update_available_quantity(
                self.product_x,
                location,
                qty,
                lot_id=quant.lot_id or None,
                package_id=package,
                owner_id=quant.owner_id or None,
            )
        delivered = package.quant_ids.filtered(
            lambda quant: quant.location_id == self.customer_loc
        )
        self.assertEqual(sum(delivered.mapped("quantity")), 6)
        self.picking_type_out.reservation_method = "manual"
        later = self._delivery(self.product_x, 10, assign=False)
        values = {
            "move_id": later.move_ids.id,
            "picking_id": later.id,
            "product_id": self.product_x.id,
            "uom_id": self.product_x.uom_id.id,
            "location_id": self.shelf.id,
            "location_dest_id": self.customer_loc.id,
            "package_id": package.id,
            "lot_id": package.quant_ids.lot_id[:1].id,
            "quantity": 0,
            "picked": True,
            "qty_picked": 5,
        }
        lines = self.env["stock.move.line"].with_user(self.picker)
        with self.assertRaises(ValidationError) as caught:
            lines.create(values)
        self.assertIn(package.name, str(caught.exception))
        self.assertEqual(lines.create(dict(values, qty_picked=4)).qty_picked, 4)

    def test_whole_pallet_of_a_single_exit_is_counted(self):
        """Sur une sortie seule, rien ne change : la palette entière se compte
        au scan, sans refus."""
        single = self._delivery(self.product_x, 10)
        package = single.move_line_ids.package_id
        self.assertEqual(len(package), 1)
        action = single.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self._scan(screen, package)
        self.assertEqual(self._picked(single, package), 10, screen.message)
        self.assertNotEqual(screen.message_type, "more_match", screen.message)

    def _mixed_batch_screen(self):
        """Une sortie armée (X) et une sortie (Y) qu'un responsable a passée
        sur un type de sortie non armé, une fois dans le lot : Odoo ne
        revérifie le lot qu'à l'ajout d'un bon."""
        unarmed_type = self.picking_type_out.copy(
            {"name": "Sortie non armée 534", "sequence_code": "OUT534"}
        )
        unarmed_type.wms_scan_required = False
        armed = self._delivery(self.product_x, 10)
        unarmed = self._delivery(self.product_y, 10)
        screen_pickings = armed | unarmed
        batch = self.env["stock.picking.batch"].create(
            {"picking_ids": [Command.set(screen_pickings.ids)]}
        )
        unarmed.picking_type_id = unarmed_type
        self.assertTrue(armed._wms_exit_scan_required())
        self.assertFalse(unarmed._wms_exit_scan_required())
        action = batch.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self.assertFalse(screen.picking_id)
        self.assertEqual(screen.option_group_id.barcode_guided_mode, "guided")
        return armed, unarmed, screen

    def test_no_card_switch_towards_an_unarmed_delivery(self):
        armed, unarmed, screen = self._mixed_batch_screen()
        package = self.packages["LY1"]
        self.assertEqual(unarmed.move_line_ids.package_id, package)
        self._on_card_of(screen, armed)
        current = screen.todo_line_id
        self._scan(screen, package)
        self.assertEqual(screen.todo_line_id, current, screen.message)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertFalse(self._picked(unarmed, package))

    def test_card_switch_towards_the_armed_delivery(self):
        armed, unarmed, screen = self._mixed_batch_screen()
        package = armed.move_line_ids.package_id
        self.assertEqual(len(package), 1)
        self._on_card_of(screen, unarmed)
        self._scan(screen, package)
        # L'écran est passé sur la carte de la sortie armée, et la palette
        # entière y est comptée au scan : l'écran va ensuite à la carte
        # restante. Sans changement de carte, « Wrong product ».
        self.assertEqual(self._picked(armed, package), 10, screen.message)
        self.assertNotIn("Wrong product", screen.message or "")
        self.assertFalse(self._picked(unarmed, package))
