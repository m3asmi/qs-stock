# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Un code refusé par l'écran de scan armé dit pourquoi, et quoi faire
(tâche 538).

OCA ne connaît que « Barcode not found with this screen values » et « Wrong
product » : le cariste ne savait pas s'il avait scanné le carton au lieu de la
palette, le nom d'une position, une palette alors qu'une autre attend encore
sur l'écran, ou la palette déjà remplacée. Sous le scan bloquant de
``wms_scan_enforce``, l'écran nomme chacun de ces cas ; un emplacement refusé
nomme celui qui est attendu. Un écran non armé garde les messages d'OCA.
"""

from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase

from .test_putaway_scan import PutawayScanCase


def _read(screen, barcode):
    """Lire un code, comme le fait le client web."""
    screen._barcode_scanned = barcode
    screen._on_barcode_scanned()
    screen.dummy_on_barcode_scanned()


@contextmanager
def _record_sounds(env):
    """Les sons envoyés pendant le bloc, dans l'ordre : ``["ok"]``…"""
    sounds = []
    bus_class = type(env["bus.bus"])
    send = bus_class._sendone

    def recording(bus, target, notification_type, message):
        if notification_type == "stock_barcodes_sound":
            sounds.append(message["sound"])
        return send(bus, target, notification_type, message)

    with patch.object(bus_class, "_sendone", recording):
        yield sounds


def _screen_state(screen):
    """Ce que l'écran montre et ce que le bon a déjà de scanné."""
    return (
        screen.step,
        screen.package_id,
        screen.product_id,
        screen.lot_id,
        screen.product_qty,
        screen.location_id,
        screen.location_dest_id,
        [
            (line.qty_picked, line.barcode_scanned)
            for line in screen.picking_id.move_line_ids
        ],
    )


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanNotFoundMessages(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier Messages",
                "login": "magasinier.messages.538",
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
        cls.product_x = cls._make_product("Article Message X", "PMX-538")
        cls.product_x.barcode = "3760000538001"
        cls.product_y = cls._make_product("Article Message Y", "PMY-538")
        # Deux palettes de X : une sortie de 10 en réserve une, l'autre reste
        # libre ; une palette réservée de Y et une libre.
        pallets = {
            name: cls._make_pallet(
                product, 10, owner=cls.alpha, expiry_date=date(2027, 5, 1), name=name
            )
            for product, name in (
                (cls.product_x, "X1"),
                (cls.product_x, "X9"),
                (cls.product_y, "Y1"),
                (cls.product_y, "Y9"),
            )
        }
        for pallet in pallets.values():
            pallet.package_id.quant_ids.owner_id = cls.alpha
        cls.packages = {name: pallet.package_id for name, pallet in pallets.items()}
        # Une position du plan, sans code-barres.
        cls.position = cls.env["stock.location"].create(
            {"name": "C9-R01-E1-P22", "usage": "internal", "location_id": cls.shelf.id}
        )

    # ------------------------------------------------------------------
    # Le décor
    # ------------------------------------------------------------------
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

    def _x_delivery(self):
        """Une sortie de 10 X : une palette réservée, l'autre libre."""
        picking = self._delivery(((self.product_x, 10),))
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 1)
        free = (self.packages["X1"] | self.packages["X9"]) - reserved
        return picking, reserved, free

    def _screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _message(self, screen):
        return screen.message or ""

    # ------------------------------------------------------------------
    # Les cas
    # ------------------------------------------------------------------
    def test_carton_code_on_an_exit_says_scan_the_pallet(self):
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, self.product_x.barcode)
        message = self._message(screen)
        self.assertIn("Article code", message)
        self.assertIn(self.product_x.name, message)
        self.assertIn("scan the pallet label", message)
        self.assertNotIn("Barcode not found", message)
        self.assertFalse(screen.package_id)

    def test_lot_code_on_an_exit_says_scan_the_pallet(self):
        # Par la fabrique : elle pose la catégorie qu'un module installé après
        # peut exiger (``wms_onssa_ma``).
        product = self._make_product("Article Lot 538", "PML-538")
        product.tracking = "lot"
        lot = self.env["stock.lot"].create({"name": "LOT-538-A", "product_id": product.id})
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, lot.name)
        message = self._message(screen)
        self.assertIn("Lot code", message)
        self.assertIn("scan the pallet label", message)
        self.assertNotIn("Barcode not found", message)

    def test_free_pallet_of_another_line_names_that_line(self):
        """La palette libre de l'article d'une autre ligne : l'écran reste sur
        sa carte (tâche 532), et la confirmation dit d'ouvrir l'autre ligne."""
        picking = self._delivery(((self.product_x, 10), (self.product_y, 10)))
        screen = self._screen(picking)
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        free_y = (self.packages["Y1"] | self.packages["Y9"]) - (
            picking.move_line_ids.package_id
        )
        self.assertEqual(len(free_y), 1)
        _read(screen, free_y.name)
        self.assertEqual(screen.package_id, free_y, screen.message)
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        message = self._message(screen)
        self.assertIn("another line of this transfer", message)
        self.assertIn(self.product_y.name, message)
        self.assertNotIn("Wrong product", message)
        self.assertNotIn(free_y, picking.move_line_ids.package_id)
        # Ce que le message demande : sur la ligne de Y, la palette se lit, et
        # l'échange demande son motif.
        card_y = screen.todo_line_ids.filtered(
            lambda todo: todo.product_id == self.product_y
        )
        screen.action_clean_values()
        screen.determine_todo_action(forced_todo_line=card_y)
        _read(screen, free_y.name)
        self.assertEqual(screen.package_id, free_y, screen.message)
        self.assertTrue(screen.wms_swap_required, screen.message)

    def test_position_name_on_an_exit_says_what_the_step_reads(self):
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        step_names = screen.option_group_id.option_ids.filtered(
            lambda option: option.step == screen.step and option.to_scan
        ).mapped("name")
        self.assertTrue(step_names)
        _read(screen, self.position.name)
        message = self._message(screen)
        self.assertIn("is a location name", message)
        self.assertIn(self.position.display_name, message)
        for name in step_names:
            self.assertIn(name, message)
        self.assertNotIn("Barcode not found", message)

    def test_screen_without_a_transfer_says_open_one(self):
        """Un écran de type ouvert avant que le type soit armé : il n'a pas de
        bon, et le type l'est maintenant."""
        self.picking_type_out.wms_scan_required = False
        action = self.picking_type_out.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self.assertFalse(screen.picking_id)
        self.picking_type_out.wms_scan_required = True
        _read(screen, "NOTHING-538")
        message = self._message(screen)
        self.assertIn("No transfer on this screen", message)
        self.assertNotIn("Barcode not found", message)

    def test_screen_without_a_transfer_comes_before_the_carton_code(self):
        """Sans bon, « scannez la palette » ne mènerait nulle part : l'écran dit
        d'abord d'ouvrir une opération."""
        self.picking_type_out.wms_scan_required = False
        action = self.picking_type_out.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self.picking_type_out.wms_scan_required = True
        _read(screen, self.product_x.barcode)
        message = self._message(screen)
        self.assertIn("No transfer on this screen", message)
        self.assertNotIn("Article code", message)

    def test_carton_code_on_a_step_that_reads_the_article_keeps_oca(self):
        """Une étape qui lit l'article ou le lot : le code du carton y est
        attendu, son refus n'est pas « scannez la palette »."""
        self.picking_type_out.barcode_option_group_id.option_ids.filtered(
            lambda option: option.field_name == "lot_id"
        ).to_scan = True
        orphan = self._make_product("Article Sans Stock 538", "PMO-538")
        orphan.barcode = "3760000538777"
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        self.assertTrue(
            screen.option_group_id.option_ids.filtered(
                lambda option: option.step == screen.step
                and option.to_scan
                and option.field_name == "lot_id"
            )
        )
        _read(screen, orphan.barcode)
        message = self._message(screen)
        self.assertNotIn("Article code", message)
        self.assertIn("Barcode not found", message)

    def test_a_name_shared_by_two_locations_names_no_path(self):
        twin = self.env["stock.location"].create(
            {"name": self.position.name, "usage": "internal", "location_id": self.stock.id}
        )
        self.assertNotEqual(twin.display_name, self.position.display_name)
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, self.position.name)
        message = self._message(screen)
        self.assertIn("is a location name", message)
        self.assertNotIn(self.position.display_name, message)
        self.assertNotIn(twin.display_name, message)

    def test_oca_generic_text_is_recognised_in_french(self):
        """Écran en français : le texte générique d'OCA est traduit par son
        propre catalogue, et il est reconnu et remplacé."""
        self.env["res.lang"]._activate_lang("fr_FR")
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking).with_context(lang="fr_FR")
        _read(screen, self.product_x.barcode)
        message = self._message(screen)
        self.assertIn("Code de l'article", message)
        self.assertNotIn("introuvable", message)

    def test_oca_text_is_recognised_in_the_language_oca_writes_it(self):
        """La langue est celle que le ``_()`` d'OCA prend : celle du contexte
        quand il en porte une, sinon celle de l'utilisateur (tâche 540)."""
        self.env["res.lang"]._activate_lang("fr_FR")
        self.picker.lang = "fr_FR"
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        # Le contexte dit l'anglais, l'utilisateur le français : l'anglais.
        _read(screen.with_context(lang="en_US"), self.product_x.barcode)
        self.assertIn("Article code", self._message(screen))
        # Sans langue au contexte : celle de l'utilisateur.
        _read(screen.with_context(lang=None), self.product_x.barcode)
        message = self._message(screen)
        self.assertIn("Code de l'article", message)
        self.assertNotIn("introuvable", message)

    def test_carton_code_with_a_pallet_on_screen_keeps_oca(self):
        """La palette est à l'écran, l'étape attend autre chose qu'une
        palette : « scannez l'étiquette de la palette » n'y mène à rien. L'étape
        lit autre chose (sa quantité, rendue à lire) : c'est la palette à
        l'écran qui garde le texte d'OCA, pas une étape sans option."""
        picking = self._delivery(((self.product_x, 5),))
        reserved = picking.move_line_ids.package_id
        screen = self._screen(picking)
        _read(screen, reserved.name)
        self.assertEqual(screen.package_id, reserved, screen.message)
        other = screen.option_group_id.option_ids.filtered(
            lambda option: option.step == screen.step
            and option.field_name not in ("package_id", "product_id", "lot_id")
        )[:1]
        self.assertTrue(other, "l'étape de la palette lue a une autre option")
        other.to_scan = True
        self.assertTrue(screen._wms_step_options())
        self.assertFalse(
            screen._wms_step_reads("package_id", "product_id", "lot_id")
        )
        _read(screen, self.product_x.barcode)
        message = self._message(screen)
        self.assertNotIn("Article code", message)
        self.assertIn("Barcode not found", message)

    def _armed_receipt(self):
        """Une réception armée de 5 X, depuis le fournisseur, confirmée."""
        supplier = self.env.ref("stock.stock_location_suppliers")
        receipt_type = self.env["stock.picking.type"].create(
            {
                "name": "Réception 540",
                "code": "incoming",
                "sequence_code": "REC540",
                "warehouse_id": self.stock.warehouse_id.id,
                "default_location_src_id": supplier.id,
                "default_location_dest_id": self.stock.id,
                "barcode_option_group_id": self.env.ref(
                    "wms_scan_enforce.stock_barcodes_option_group_reception_putaway"
                ).id,
                "wms_scan_required": True,
            }
        )
        vals = {
            "picking_type_id": receipt_type.id,
            "location_id": supplier.id,
            "location_dest_id": self.stock.id,
            "partner_id": self.alpha.id,
            "owner_id": self.alpha.id,
            "move_ids": [
                Command.create(
                    {
                        "product_id": self.product_x.id,
                        "product_uom_qty": 5,
                        "uom_id": self.product_x.uom_id.id,
                        "location_id": supplier.id,
                        "location_dest_id": self.stock.id,
                    }
                )
            ],
        }
        if "wms_valeur_declaree" in self.env["stock.picking"]._fields:
            vals["wms_valeur_declaree"] = 1000
        picking = self.env["stock.picking"].create(vals)
        picking.action_confirm()
        return picking

    def test_article_code_on_an_armed_receipt_keeps_oca(self):
        """Hors sortie, le code de l'article n'appelle pas le conseil de la
        sortie : la réception armée, sur l'étape de la palette, garde le texte
        d'OCA."""
        picking = self._armed_receipt()
        screen = self._screen(picking)
        self.assertEqual(screen.picking_type_code, "incoming")
        self.assertFalse(screen._wms_step_reads("product_id", "lot_id"))
        _read(screen, self.product_x.barcode)
        message = self._message(screen)
        self.assertNotIn("Article code", message)
        self.assertIn("Barcode not found", message)

    def test_position_name_on_a_step_without_scan_keeps_oca(self):
        """Une étape qui ne lit aucun code : ni « scannez l'étiquette de
        l'emplacement », ni une liste vide de ce qu'elle lit."""
        picking = self._delivery(((self.product_x, 5),))
        reserved = picking.move_line_ids.package_id
        screen = self._screen(picking)
        _read(screen, reserved.name)
        self.assertEqual(screen.package_id, reserved, screen.message)
        self.assertFalse(screen._wms_step_options())
        _read(screen, self.position.name)
        message = self._message(screen)
        self.assertNotIn("is a location name", message)
        self.assertIn("Barcode not found", message)

    def test_a_precise_message_is_kept_where_a_reason_would_fire(self):
        """« The product type is not allowed », lu sur l'écran d'un type sans
        bon : le conseil « ouvrez une opération » se donnerait sur le texte
        générique, pas sur ce refus précis."""
        self.picking_type_out.barcode_option_group_id.option_ids.filtered(
            lambda option: option.field_name == "product_id"
        ).to_scan = True
        service = self.env["product.product"].create(
            {"name": "Service 540", "type": "service", "barcode": "3760000540999"}
        )
        self.picking_type_out.wms_scan_required = False
        action = self.picking_type_out.with_user(self.picker).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self.picking_type_out.wms_scan_required = True
        self.assertTrue(screen._wms_no_transfer_reason())
        _read(screen, service.barcode)
        self.assertEqual(screen.message_type, "not_found")
        message = self._message(screen)
        self.assertIn("The product type is not allowed", message)
        self.assertNotIn("No transfer on this screen", message)

    def test_reserved_pallet_while_a_free_one_waits_says_clear_it_first(self):
        """Sonde du 12 novembre 2026 : la palette libre lue et non confirmée,
        la réservée répondait « Barcode not found with this screen values »."""
        picking, reserved, free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, free.name)
        self.assertEqual(screen.package_id, free, screen.message)
        self.assertTrue(screen.wms_swap_required)
        _read(screen, reserved.name)
        message = self._message(screen)
        self.assertIn("is still on screen", message)
        self.assertIn(free.name, message)
        self.assertIn("Clear", message)
        self.assertNotIn("Barcode not found", message)
        self.assertEqual(screen.package_id, free)
        # Ce que le message demande : l'écran vidé, la palette réservée se lit,
        # et la sortie la prend entière dès le scan.
        screen.action_clean_values()
        _read(screen, reserved.name)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == reserved)
        self.assertEqual(line.qty_picked, 10, screen.message)
        self.assertFalse(picking.move_line_ids.filtered(lambda ml: ml.package_id == free))

    def test_replaced_pallet_after_a_whole_swap_says_the_line_is_covered(self):
        """Sonde du 12 novembre 2026 : l'échange a couvert tout le mouvement,
        plus de carte ; la palette remplacée répondait « Wrong product »."""
        picking, reserved, free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, free.name)
        self.assertEqual(screen.package_id, free, screen.message)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        swapped = picking.move_line_ids.filtered(lambda ml: ml.package_id == free)
        self.assertEqual(swapped.wms_swap_replaced_package_id, reserved)
        # Plus de carte : la palette remplacée se lit, sans ligne guidée, et la
        # confirmation la refuse.
        _read(screen, reserved.name)
        self.assertEqual(screen.package_id, reserved, screen.message)
        self.assertFalse(screen.guided_product_id)
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        message = self._message(screen)
        self.assertIn("already covers this line", message)
        self.assertIn(reserved.name, message)
        self.assertIn(free.name, message)
        self.assertNotIn("Wrong product", message)
        self.assertFalse(
            picking.move_line_ids.filtered(lambda ml: ml.package_id == reserved).qty_picked
        )

    def test_replaced_pallet_still_needed_after_a_partial_swap_is_taken(self):
        """L'échange n'a couvert qu'une part du mouvement : la palette
        remplacée sert encore à la ligne, et rien ne dit qu'elle est couverte."""
        product = self._make_product("Article Echange Partiel", "PMZ-538")
        packages = self.env["stock.package"]
        for name in ("Z1", "Z2", "Z3"):
            package = self._make_pallet(
                product, 10, owner=self.alpha, expiry_date=date(2027, 5, 1), name=name
            ).package_id
            package.quant_ids.owner_id = self.alpha
            packages |= package
        picking = self._delivery(((product, 20),))
        free = packages - picking.move_line_ids.package_id
        self.assertEqual(len(free), 1)
        screen = self._screen(picking)
        _read(screen, free.name)
        self.assertEqual(screen.package_id, free, screen.message)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        replaced = picking.move_line_ids.filtered(
            lambda ml: ml.package_id == free
        ).wms_swap_replaced_package_id
        self.assertTrue(replaced)
        _read(screen, replaced.name)
        self.assertEqual(screen.package_id, replaced, screen.message)
        self.assertEqual(screen.guided_product_id, product)
        self.assertFalse(screen._wms_wrong_product_reason())
        screen.product_qty = 10
        self.assertTrue(screen.action_confirm(), screen.message)
        self.assertNotIn("already covers this line", self._message(screen))
        taken = picking.move_line_ids.filtered(lambda ml: ml.package_id == replaced)
        self.assertEqual(sum(taken.mapped("qty_picked")), 10)

    def test_rescanning_the_pending_pallet_keeps_the_oca_message(self):
        picking, _reserved, free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, free.name)
        self.assertEqual(screen.package_id, free, screen.message)
        _read(screen, free.name)
        message = self._message(screen)
        self.assertIn("Barcode not found", message)
        self.assertNotIn("is still on screen", message)

    def test_pending_reason_needs_a_step_that_reads_no_pallet(self):
        picking, reserved, free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, free.name)
        self.assertEqual(screen.package_id, free, screen.message)
        package_steps = screen.option_group_id.option_ids.filtered(
            lambda option: option.to_scan and option.field_name == "package_id"
        ).mapped("step")
        self.assertNotIn(screen.step, package_steps)
        screen.barcode = reserved.name
        self.assertIn(reserved.name, screen._wms_pending_pallet_reason())
        screen.step = package_steps[0]
        self.assertFalse(screen._wms_pending_pallet_reason())

    def test_a_precise_not_found_message_is_kept(self):
        """Un refus « not_found » qu'une option a motivé n'est pas récrit :
        l'article d'un type non permis, lu sur une étape qui lit l'article."""
        self.picking_type_out.barcode_option_group_id.option_ids.filtered(
            lambda option: option.field_name == "product_id"
        ).to_scan = True
        service = self.env["product.product"].create(
            {"name": "Service 538", "type": "service", "barcode": "3760000538999"}
        )
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, service.barcode)
        self.assertEqual(screen.message_type, "not_found")
        message = self._message(screen)
        self.assertIn("The product type is not allowed", message)
        self.assertNotIn("Article code", message)

    def test_pallet_stored_elsewhere_names_its_location(self):
        """L'écran, que le client écrit, montre un autre emplacement que celui
        de la palette : le refus nomme l'emplacement de la palette."""
        # Une sortie de 5 : la palette de 10 n'est pas comptée entière au scan.
        picking = self._delivery(((self.product_x, 5),))
        reserved = picking.move_line_ids.package_id
        # L'autre palette de X est à la position : du stock y est disponible,
        # seul l'emplacement de la palette lue est en cause.
        free = (self.packages["X1"] | self.packages["X9"]) - reserved
        free.quant_ids.sudo().write({"location_id": self.position.id})
        screen = self._screen(picking)
        _read(screen, reserved.name)
        self.assertEqual(screen.package_id, reserved, screen.message)
        screen.location_id = self.position
        screen.product_qty = 5
        self.assertFalse(screen.action_confirm())
        message = self._message(screen)
        self.assertIn("Wrong location", message)
        self.assertIn(self.shelf.display_name, message)

    def test_pallet_outside_the_source_names_the_expected_location(self):
        """Une palette libre hors de la source du bon : l'écran garde
        l'emplacement de la ligne guidée, que le refus nomme."""
        picking, _reserved, free = self._x_delivery()
        outside = self.env["stock.location"].create(
            {
                "name": "Hors source 538",
                "location_id": picking.location_id.location_id.id,
                "usage": "internal",
            }
        )
        free.quant_ids.sudo().write({"location_id": outside.id})
        screen = self._screen(picking)
        guided = screen.guided_location_id
        self.assertTrue(guided)
        screen.location_id = outside
        _read(screen, free.name)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        screen.product_qty = 10
        self.assertFalse(screen.action_confirm())
        message = self._message(screen)
        self.assertIn("Wrong location", message)
        self.assertIn(guided.display_name, message)
        self.assertNotIn(free, picking.move_line_ids.package_id)

    # ------------------------------------------------------------------
    # Le code-barres d'un emplacement à une étape qui n'en lit pas
    # (signalement du 13 novembre 2026)
    # ------------------------------------------------------------------
    def _location_with_barcode(self, location, barcode):
        """Un code-barres à l'emplacement, posé par l'administrateur : celui
        lu à l'écran l'est sous l'utilisateur du stock."""
        location = self.env["stock.location"].browse(location.id)
        if not location.barcode:
            location.barcode = barcode
        return location

    def test_source_location_at_the_pallet_step_is_confirmed(self):
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        self.assertFalse(screen._wms_step_reads("location_id", "location_dest_id"))
        source = screen.location_id
        self.assertTrue(source)
        self._location_with_barcode(source, "LOC-SRC-552")
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            _read(screen, source.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "info", message)
        self.assertIn("confirmed", message)
        self.assertIn(source.display_name, message)
        for name in screen._wms_step_options().mapped("name"):
            self.assertIn(name, message)
        self.assertNotIn("Barcode not found", message)
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(sounds, ["ok"])

    def test_pallet_location_after_the_pallet_scan_is_confirmed(self):
        # Une sortie de 5 : la palette de 10 n'est pas comptée entière au scan.
        picking = self._delivery(((self.product_x, 5),))
        reserved = picking.move_line_ids.package_id
        screen = self._screen(picking)
        _read(screen, reserved.name)
        self.assertEqual(screen.package_id, reserved, screen.message)
        location = self._location_with_barcode(reserved.location_id, "LOC-PAL-552")
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            _read(screen, location.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "info", message)
        self.assertIn("confirmed", message)
        self.assertIn(location.display_name, message)
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(screen.package_id, reserved)
        self.assertEqual(sounds, ["ok"])

    def test_another_internal_location_is_refused_naming_the_source(self):
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        source = screen.location_id
        self.assertTrue(source)
        other = self.env["stock.location"].create(
            {
                "name": "Autre allée 552",
                "usage": "internal",
                "location_id": self.stock.id,
                "barcode": "LOC-OTHER-552",
            }
        )
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            _read(screen, other.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "not_found", message)
        self.assertIn("is not the location to take from", message)
        self.assertIn(other.display_name, message)
        self.assertIn(source.display_name, message)
        for name in screen._wms_step_options().mapped("name"):
            self.assertIn(name, message)
        self.assertNotIn("Barcode not found", message)
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(sounds, ["ko"])

    def test_open_line_source_without_a_guided_line_is_unchanged(self):
        """Sans ligne guidée, sans emplacement ni palette à l'écran, l'écran
        n'a pas de source : l'emplacement d'où une ligne ouverte de la sortie
        prend reste refusé, comme avant la tâche 558."""
        picking, reserved, _free = self._x_delivery()
        line = picking.move_line_ids
        self.assertEqual(line.package_id, reserved)
        self.assertLess(line.qty_picked, line.quantity)
        source = self._location_with_barcode(line.location_id, "LOC-S4-558")
        screen = self._screen(picking)
        screen.location_id = False
        screen.todo_line_id = False
        self.assertFalse(screen.package_id)
        self.assertFalse(screen._wms_step_reads("location_id", "location_dest_id"))
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            _read(screen, source.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "not_found", message)
        self.assertIn("is not the location to take from", message)
        self.assertIn(source.display_name, message)
        self.assertNotIn("confirmed", message)
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(sounds, ["ko"])

    def _two_source_delivery(self):
        """Une sortie de X et de Y, les palettes de X en A, celles de Y en B :
        la ligne guidée, celle de X, prend en A."""
        aisle_a, aisle_b = self.env["stock.location"].create(
            [
                {
                    "name": f"Allée {name} 558",
                    "usage": "internal",
                    "location_id": self.stock.id,
                    "barcode": f"LOC-{name}-558",
                }
                for name in ("A", "B")
            ]
        )
        for name, aisle in (
            ("X1", aisle_a),
            ("X9", aisle_a),
            ("Y1", aisle_b),
            ("Y9", aisle_b),
        ):
            self.packages[name].quant_ids.sudo().write({"location_id": aisle.id})
        picking = self._delivery(((self.product_x, 10), (self.product_y, 10)))
        lines = picking.move_line_ids
        self.assertEqual(
            lines.filtered(lambda line: line.product_id == self.product_x).location_id,
            aisle_a,
        )
        self.assertEqual(
            lines.filtered(lambda line: line.product_id == self.product_y).location_id,
            aisle_b,
        )
        screen = self._screen(picking)
        screen.location_id = False
        self.assertEqual(screen.todo_line_id.product_id, self.product_x)
        self.assertEqual(screen.guided_location_id, aisle_a)
        self.assertFalse(screen.package_id)
        self.assertFalse(screen._wms_step_reads("location_id", "location_dest_id"))
        return screen, aisle_a, aisle_b

    def test_other_line_source_while_a_line_is_guided_is_refused(self):
        """L'écran guide la ligne de X, qui prend en A : B, d'où prend une
        autre ligne ouverte, n'est pas l'emplacement de prise (relecture de la
        tâche 558)."""
        screen, _aisle_a, aisle_b = self._two_source_delivery()
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            _read(screen, aisle_b.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "not_found", message)
        self.assertIn("is not the location to take from", message)
        self.assertIn(aisle_b.display_name, message)
        self.assertNotIn("confirmed", message)
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(sounds, ["ko"])

    def test_guided_line_source_is_confirmed(self):
        """L'emplacement de la ligne guidée est confirmé, rien ne change à
        l'écran (tâche 558)."""
        screen, aisle_a, _aisle_b = self._two_source_delivery()
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            _read(screen, aisle_a.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "info", message)
        self.assertIn("confirmed", message)
        self.assertIn(aisle_a.display_name, message)
        self.assertNotIn("is not the location to take from", message)
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(sounds, ["ok"])

    def _guided_x_line(self, screen):
        """La ligne de X que l'écran guide, prise en A."""
        line = screen.todo_line_id.line_ids
        self.assertEqual(len(line), 1)
        self.assertEqual(line.product_id, self.product_x)
        return self.env["stock.move.line"].browse(line.id)

    def test_guided_line_picked_elsewhere_is_refused(self):
        """La ligne guidée a été prise entière depuis, par un autre
        magasinier : son emplacement n'attend plus rien et n'est plus confirmé
        (tâche 558)."""
        screen, aisle_a, _aisle_b = self._two_source_delivery()
        guided = screen.todo_line_id
        line = self._guided_x_line(screen)
        line.qty_picked = line.quantity
        self.assertTrue(line.picked)
        self.assertEqual(screen.todo_line_id, guided)
        before = _screen_state(screen)
        _read(screen, aisle_a.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "not_found", message)
        self.assertIn("is not the location to take from", message)
        self.assertNotIn("confirmed", message)
        self.assertEqual(_screen_state(screen), before)

    def test_guided_line_partly_picked_keeps_its_source(self):
        """La ligne guidée prise en partie attend encore le reste : son
        emplacement reste confirmé (tâche 558)."""
        screen, aisle_a, _aisle_b = self._two_source_delivery()
        line = self._guided_x_line(screen)
        line.qty_picked = line.quantity - 4
        self.assertTrue(line.picked)
        before = _screen_state(screen)
        _read(screen, aisle_a.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "info", message)
        self.assertIn("confirmed", message)
        self.assertIn(aisle_a.display_name, message)
        self.assertEqual(_screen_state(screen), before)

    def test_internal_location_before_the_product_on_a_receipt_is_unchanged(self):
        """Une réception prend chez le fournisseur, pas dans le stock : un
        emplacement interne lu avant l'article reste refusé comme avant la
        tâche 558, sans être confirmé par les lignes du bon (demande de
        biz-mkz)."""
        picking = self._armed_receipt()
        other = self.env["stock.location"].create(
            {
                "name": "Allée réception 558",
                "usage": "internal",
                "location_id": self.stock.id,
                "barcode": "LOC-REC-558",
            }
        )
        screen = self._screen(picking)
        self.assertEqual(screen.picking_type_code, "incoming")
        self.assertEqual(picking.move_ids.location_id.usage, "supplier")
        self.assertFalse(screen.package_id)
        self.assertFalse(screen.product_id)
        expected = ", ".join(screen._wms_step_options().mapped("name"))
        self.assertTrue(expected)
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            _read(screen, other.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "not_found", message)
        self.assertEqual(
            message,
            f"{other.barcode} ({other.display_name} is not the location to take "
            f"from: this step reads {expected}.)",
        )
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(sounds, ["ko"])

    def test_source_barcode_shared_with_another_company_is_confirmed(self):
        """Le code-barres d'un emplacement n'est unique que par société
        (``stock.location._barcode_company_uniq``) : deux sociétés actives,
        chacune un emplacement interne au même code ; celui de l'écran est
        confirmé, pas l'autre refusé (tâche 554)."""
        company_b = self.env["res.company"].create({"name": "Société B 554"})
        self.picker.company_ids = [Command.link(company_b.id)]
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        self.assertEqual(screen.env.companies, self.stock.company_id | company_b)
        source = self._location_with_barcode(screen.location_id, "LOC-SRC-554")
        other = self.env["stock.location"].create(
            {
                "name": "AAA Société B 554",
                "usage": "internal",
                "company_id": company_b.id,
                "barcode": source.barcode,
            }
        )
        # Au premier trouvé, la recherche prendrait l'emplacement de l'autre
        # société.
        self.assertEqual(
            self.env["stock.location"].search(
                [("usage", "=", "internal"), ("barcode", "=", source.barcode)],
                limit=1,
            ),
            other,
        )
        before = _screen_state(screen)
        _read(screen, source.barcode)
        message = self._message(screen)
        self.assertEqual(screen.message_type, "info", message)
        self.assertIn("confirmed", message)
        self.assertIn(source.display_name, message)
        self.assertNotIn(other.name, message)
        self.assertEqual(_screen_state(screen), before)

    def test_location_of_a_company_not_active_is_not_answered(self):
        """Sans règle d'accès (sudo, tâche planifiée), un emplacement d'une
        société qui n'est pas active n'est ni confirmé ni nommé (tâche 554)."""
        company_b = self.env["res.company"].create({"name": "Société B 554"})
        other = self.env["stock.location"].create(
            {
                "name": "Allée Société B 554",
                "usage": "internal",
                "company_id": company_b.id,
                "barcode": "LOC-B-554",
            }
        )
        picking, _reserved, _free = self._x_delivery()
        main = self.stock.company_id.ids
        action = picking.with_context(allowed_company_ids=main).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_context(allowed_company_ids=main)
            .browse(action["res_id"])
        )
        self.assertTrue(screen.env.su)
        self.assertEqual(screen.env.companies, self.stock.company_id)
        before = _screen_state(screen)
        _read(screen, other.barcode)
        message = self._message(screen)
        self.assertNotIn("is not the location to take from", message)
        self.assertNotIn("confirmed", message)
        self.assertNotIn(other.name, message)
        self.assertEqual(_screen_state(screen), before)

    def test_location_barcode_on_an_unarmed_screen_keeps_oca(self):
        self.picking_type_out.wms_scan_required = False
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        source = self._location_with_barcode(screen.location_id, "LOC-SRC-552")
        _read(screen, source.barcode)
        message = self._message(screen)
        self.assertIn("Barcode not found with this screen values", message)
        self.assertNotIn("confirmed", message)

    def test_location_name_keeps_the_name_message(self):
        """Le nom d'un emplacement qui a aussi un code-barres : le message du
        nom (tâche 538), pas la confirmation ni le refus."""
        self.position.barcode = "LOC-POS-552"
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, self.position.name)
        message = self._message(screen)
        self.assertIn("is a location name", message)
        self.assertNotIn("is not the location to take from", message)

    def test_unarmed_screen_keeps_the_oca_messages(self):
        self.picking_type_out.wms_scan_required = False
        picking, _reserved, _free = self._x_delivery()
        screen = self._screen(picking)
        _read(screen, self.product_x.barcode)
        self.assertIn("Barcode not found with this screen values", self._message(screen))
        _read(screen, self.position.name)
        self.assertIn("Barcode not found with this screen values", self._message(screen))
        self.assertNotIn("location name", self._message(screen))


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanNotFoundPutaway(PutawayScanCase):
    def test_position_name_at_the_destination_says_scan_its_label(self):
        position = self.env["stock.location"].create(
            {"name": "C9-R02-E1-P05", "usage": "internal", "location_id": self.stock.id}
        )
        picking = self._putaway()
        screen = self._screen(picking)
        package = picking.move_line_ids.package_id
        self._read(screen, package.name)
        self.assertEqual(screen.package_id, package, screen.message)
        self._read(screen, position.name)
        message = screen.message or ""
        self.assertIn("is a location name", message)
        self.assertIn("scan the label of the location", message)
        self.assertNotIn("Barcode not found", message)
        self.assertFalse(screen.location_dest_id == position)

    def test_article_code_on_an_armed_internal_type_keeps_oca(self):
        """Hors sortie, le code de l'article n'appelle pas le conseil de la
        sortie : l'écran du rangement garde le texte d'OCA (tâche 540)."""
        self.product_a.barcode = "3760000540001"
        picking = self._putaway()
        screen = self._screen(picking)
        self.assertEqual(screen.picking_type_code, "internal")
        self._read(screen, self.product_a.barcode)
        message = screen.message or ""
        self.assertNotIn("Article code", message)
        self.assertIn("Barcode not found", message)

    def test_destination_at_the_pallet_step_is_refused(self):
        picking = self._putaway()
        screen = self._screen(picking)
        self.assertTrue(screen._wms_step_reads("package_id"))
        self.assertFalse(screen._wms_step_reads("location_id", "location_dest_id"))
        expected = screen._wms_step_options().mapped("name")
        before = _screen_state(screen)
        self._read(screen, self.bin.barcode)
        message = screen.message or ""
        self.assertEqual(screen.message_type, "not_found", message)
        self.assertIn("is not the location to take from", message)
        self.assertIn(self.bin.display_name, message)
        for name in expected:
            self.assertIn(name, message)
        self.assertNotIn("Barcode not found", message)
        self.assertEqual(_screen_state(screen), before)

    def test_source_location_on_an_internal_transfer_is_confirmed(self):
        """Sur un transfert interne, l'emplacement de prise lu à l'étape de la
        palette est confirmé : rien ne change à l'écran, aucune ligne n'est
        enregistrée ni prise, malgré la règle de la palette entière posée à sa
        destination (tâche 548), qui accepte un message « info » (tâche 554)."""
        picking = self._putaway()
        screen = self._screen(picking)
        self.assertEqual(screen.picking_type_code, "internal")
        self.assertFalse(screen._wms_step_reads("location_id", "location_dest_id"))
        source = self.env["stock.location"].browse(screen.location_id.id)
        self.assertEqual(source, self.shelf)
        source.barcode = "LOC-SHELF-554"
        before = _screen_state(screen)
        with _record_sounds(self.env) as sounds:
            self._read(screen, source.barcode)
        message = screen.message or ""
        self.assertEqual(screen.message_type, "info", message)
        self.assertIn("confirmed", message)
        self.assertIn(source.display_name, message)
        self.assertNotIn("Barcode not found", message)
        self.assertEqual(_screen_state(screen), before)
        self.assertEqual(sounds, ["ok"])
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        self.assertFalse(picking.move_line_ids.filtered("picked"))
        # L'écran continue : la palette se lit ensuite.
        package = picking.move_line_ids.package_id
        self._read(screen, package.name)
        self.assertEqual(screen.package_id, package, screen.message)

    def test_the_destination_step_still_takes_a_location(self):
        picking = self._putaway()
        screen = self._screen(picking)
        package = picking.move_line_ids.package_id
        self._read(screen, package.name)
        self.assertEqual(screen.package_id, package, screen.message)
        self.assertTrue(screen._wms_step_reads("location_dest_id"))
        self._read(screen, self.bin.barcode)
        message = screen.message or ""
        self.assertNotIn("is not the location to take from", message)
        self.assertNotIn("confirmed", message)
        self.assertNotIn("Barcode not found", message)
        saved = picking.move_line_ids.filtered("barcode_scanned")
        self.assertTrue(
            screen.location_dest_id == self.bin or saved.location_dest_id == self.bin,
            message,
        )
