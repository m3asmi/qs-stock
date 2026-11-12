# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une autre palette que la palette réservée, au scan de sortie.

Décision du 11 octobre 2026 : scanner à la sortie une palette autre que celle
réservée avertit, nomme la palette réservée et exige un motif avant que le scan
ne s'applique. Le motif, la palette remplacée, l'utilisateur et la date restent
sur la ligne de mouvement, en lecture seule, et le remplacement se lit sur le
bon. Ces tests rejouent le geste du magasinier sur l'écran de scan.
"""

from datetime import date

from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.wms_outbound_request.tests.common import OutboundRequestCase


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestPalletSwapReason(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.picking_type_out.barcode_option_group_id = cls.env.ref(
            "stock_barcodes.stock_barcodes_option_group_picking_out"
        )
        cls.picking_type_out.wms_scan_required = True
        cls.picker = cls.env["res.users"].create(
            {
                "name": "Magasinier Motif",
                "login": "magasinier.motif",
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
        cls.product = cls._make_product("Article Motif", "PMO-1")
        cls.pallets = [
            cls._make_pallet(
                cls.product, 30, owner=cls.alpha, expiry_date=date(2027, 5, 1), name=n
            )
            for n in ("M1", "M2")
        ]
        # Quatre palettes de 10 d'un même article sans lot : une sortie de 20
        # en réserve deux, les deux autres restent libres.
        cls.product_four = cls._make_product("Article Quatre Palettes", "PMO-4")
        cls.four_pallets = [
            cls._make_pallet(
                cls.product_four,
                10,
                owner=cls.alpha,
                expiry_date=date(2027, 5, 1),
                name=n,
            )
            for n in ("Q1", "Q2", "Q3", "Q4")
        ]
        for pallet in cls.pallets + cls.four_pallets:
            pallet.package_id.quant_ids.owner_id = cls.alpha

    def _outgoing_picking(self, cartons=10, product=None):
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

    def _reserved_and_other(self, picking):
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 1, "une seule palette réservée")
        other = next(p.package_id for p in self.pallets if p.package_id != reserved)
        return reserved, other

    def _scan_screen(self, picking):
        action = picking.with_user(self.picker).action_barcode_scan()
        return (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )

    def _scan(self, screen, package, cartons):
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, package, screen.message)
        screen.product_qty = cartons

    def _moved_to_another_position(self, package):
        position = self.env["stock.location"].create(
            {"name": "Position sans code-barres", "location_id": self.shelf.id}
        )
        package.quant_ids.sudo().write({"location_id": position.id})
        return position

    def test_other_pallet_on_another_position_applies_with_a_reason(self):
        """Recette MKZ du 31 octobre 2026 : la palette prise à la place de la
        réservée est sur une autre position, sans code-barres."""
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        position = self._moved_to_another_position(other)
        screen = self._scan_screen(picking)
        self.assertNotEqual(screen.location_id, position)
        self._scan(screen, other, 10)
        self.assertEqual(screen.location_id, position, "l'écran suit la palette")
        self.assertTrue(screen.wms_swap_required, "l'écran avertit dès le scan")
        self.assertFalse(screen.action_confirm())
        self.assertNotIn(other, picking.move_line_ids.package_id)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(line.location_id, position)
        self.assertEqual(line.qty_picked, 10)
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)

    def test_a_pallet_barcode_follows_its_package_beside_a_namesake(self):
        """Tâche 444 : la palette lue par son code-barres, sur une autre position,
        est suivie là où est son colis, même quand un autre colis du même nom a
        du stock à l'emplacement de l'écran (décision du lead du 4 novembre)."""
        picking = self._outgoing_picking()
        _reserved, other = self._reserved_and_other(picking)
        pallet = next(p for p in self.pallets if p.package_id == other)
        position = self._moved_to_another_position(other)
        other.name = "COLIS-444-HOMONYME"
        namesake = self.env["stock.package"].create({"name": "COLIS-444-HOMONYME"})
        self.env["stock.quant"].create(
            {
                "product_id": self.product_four.id,
                "location_id": self.shelf.id,
                "quantity": 5,
                "package_id": namesake.id,
                "owner_id": self.alpha.id,
            }
        )
        screen = self._scan_screen(picking)
        screen._barcode_scanned = pallet.barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.package_id, other, screen.message)
        self.assertEqual(screen.location_id, position, "l'écran suit la palette")

    def test_a_location_written_on_the_screen_is_not_the_pallet_location(self):
        """Le client écrit l'emplacement de l'écran : le motif ne couvre que
        l'emplacement où la palette se trouve."""
        picking = self._outgoing_picking()
        _reserved, other = self._reserved_and_other(picking)
        self._moved_to_another_position(other)
        screen = self._scan_screen(picking)
        self._scan(screen, other, 10)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        screen.location_id = self.shelf
        self.assertFalse(screen.action_confirm())
        self.assertNotIn(other, picking.move_line_ids.package_id)

    def test_a_pallet_outside_the_delivery_source_is_not_swapped(self):
        picking = self._outgoing_picking()
        _reserved, other = self._reserved_and_other(picking)
        outside = self.env["stock.location"].create(
            {
                "name": "Hors de la source du bon",
                "location_id": picking.location_id.location_id.id,
                "usage": "internal",
            }
        )
        other.quant_ids.sudo().write({"location_id": outside.id})
        screen = self._scan_screen(picking)
        screen.location_id = outside
        self._scan(screen, other, 10)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self.assertFalse(screen.action_confirm())
        self.assertNotIn(other, picking.move_line_ids.package_id)

    def test_the_reserved_pallet_stays_reachable_after_another_one(self):
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        position = self._moved_to_another_position(other)
        screen = self._scan_screen(picking)
        location = screen.location_id
        self._scan(screen, other, 10)
        self.assertEqual(screen.location_id, position)
        self.assertFalse(screen.action_confirm(), "sans motif")
        screen.action_clean_values()
        self._scan(screen, reserved, 10)
        self.assertEqual(screen.location_id, location)
        self.assertFalse(screen.wms_swap_required)
        self.assertTrue(screen.action_confirm(), screen.message)

    def _two_locations_exit(self):
        """Une sortie de 60 qui réserve M1 et M2, sur deux emplacements : un
        mouvement, deux lignes (rejeu MKZ/OUT/00002 du 4 novembre 2026)."""
        position = self._moved_to_another_position(self.pallets[1].package_id)
        picking = self._outgoing_picking(cartons=60)
        packages = self.pallets[0].package_id | self.pallets[1].package_id
        self.assertEqual(len(picking.move_ids), 1)
        self.assertEqual(picking.move_line_ids.package_id, packages)
        self.assertIn(position, picking.move_line_ids.location_id)
        return picking

    def _scan_reserved(self, screen, picking, package):
        """La palette de 30 est prise entière : son scan la compte, sans
        « Enregistrer » (décision de Rachid du 2 novembre 2026)."""
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == package)
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertFalse(screen.wms_swap_required, "une palette du bon")
        self.assertEqual(line.qty_picked, 30, screen.message)
        self.assertTrue(line.barcode_scanned)
        self.assertEqual(line.location_id, package.quant_ids.location_id)
        self.assertFalse(line.wms_swap_reason)

    def _scan_both(self, order):
        """Une palette réservée par la sortie se scanne là où elle est, si cet
        emplacement est celui d'une de ses lignes, dans un ordre quelconque."""
        picking = self._two_locations_exit()
        screen = self._scan_screen(picking)
        for index in order:
            self._scan_reserved(screen, picking, self.pallets[index].package_id)
            screen.action_clean_values()

    def test_reserved_pallets_on_two_locations_first_one_first(self):
        self._scan_both((0, 1))

    def test_reserved_pallets_on_two_locations_second_one_first(self):
        self._scan_both((1, 0))

    def test_a_line_location_written_on_the_screen_is_not_where_the_pallet_is(self):
        """La palette réservée a quitté l'emplacement de sa ligne : le client qui
        remet cet emplacement sur l'écran ne la fait pas compter là."""
        picking = self._two_locations_exit()
        package = self.pallets[1].package_id
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == package)
        elsewhere = self._moved_to_another_position(package)
        self.assertNotEqual(line.location_id, elsewhere)
        # Une autre palette du même article reste à l'emplacement de la ligne :
        # le stock disponible là ne suffit pas à faire compter la palette lue.
        self._make_pallet(
            self.product, 30, owner=self.alpha, expiry_date=date(2027, 5, 1), name="M3"
        ).package_id.quant_ids.sudo().write(
            {"location_id": line.location_id.id, "owner_id": self.alpha.id}
        )
        screen = self._scan_screen(picking)
        screen._barcode_scanned = package.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        screen.package_id = package
        screen.location_id = line.location_id
        screen.product_qty = 30
        self.assertFalse(screen.action_confirm())
        self.assertFalse(line.qty_picked)

    def test_a_pallet_reserved_for_another_delivery_does_not_move_the_screen(self):
        picking = self._outgoing_picking()
        _reserved, other = self._reserved_and_other(picking)
        position = self._moved_to_another_position(other)
        other.quant_ids.sudo().reserved_quantity = 10
        screen = self._scan_screen(picking)
        screen._barcode_scanned = other.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertNotEqual(screen.location_id, position)
        self.assertFalse(screen.package_id)

    def test_a_pallet_reserved_for_another_delivery_is_refused_by_name(self):
        """Rejeu 8 du 3 novembre 2026 : la palette réservée pour un autre bon
        répondait le message générique d'OCA ; le cariste lit désormais
        pourquoi elle n'est pas prise, et pour quel bon."""
        picking = self._outgoing_picking(product=self.product_four)
        other_picking = self._outgoing_picking(product=self.product_four)
        other = other_picking.move_line_ids.package_id
        self.assertEqual(len(other), 1)
        self.assertNotIn(other, picking.move_line_ids.package_id)
        position = self._moved_to_another_position(other)
        screen = self._scan_screen(picking)
        location = screen.location_id
        screen._barcode_scanned = other.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertFalse(screen.package_id)
        self.assertEqual(screen.location_id, location)
        self.assertNotEqual(screen.location_id, position)
        self.assertIn(other.name, screen.message)
        self.assertIn(other_picking.name, screen.message)
        self.assertIn("reserved for another delivery", screen.message)

    def test_a_pallet_of_another_article_does_not_move_the_screen(self):
        picking = self._outgoing_picking()
        other = self.four_pallets[0].package_id
        position = self._moved_to_another_position(other)
        screen = self._scan_screen(picking)
        location = screen.location_id
        self.assertNotEqual(location, position)
        screen._barcode_scanned = other.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.location_id, location)
        self.assertFalse(screen.package_id)

    def test_other_pallet_without_reason_applies_nothing(self):
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)
        self._scan(screen, other, 10)
        self.assertTrue(screen.wms_swap_required, "l'écran avertit dès le scan")
        self.assertEqual(screen.wms_swap_reserved_package_ids, reserved)
        self.assertFalse(screen.action_confirm())
        self.assertIn(reserved.name, screen.message, "le message nomme la réservée")
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        self.assertNotIn(other, picking.move_line_ids.package_id)
        self.assertFalse(picking.wms_first_scan_datetime, "aucun scan appliqué")
        # Un motif fait de blancs n'en est pas un.
        screen.wms_swap_reason = "   "
        self.assertFalse(screen.action_confirm())
        self.assertNotIn(other, picking.move_line_ids.package_id)

    def test_other_pallet_with_reason_is_kept_on_the_line(self):
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)
        self._scan(screen, other, 10)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(len(line), 1)
        self.assertEqual(line.qty_picked, 10)
        self.assertEqual(line.wms_swap_reason, "Palette réservée inaccessible")
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)
        self.assertEqual(line.wms_swap_user_id, self.picker)
        self.assertTrue(line.wms_swap_datetime)
        self.assertEqual(picking.wms_pallet_swap_line_ids, line)
        self.assertFalse(screen.wms_swap_reason, "le motif ne passe pas au scan suivant")
        self.assertTrue(picking.wms_first_scan_datetime)
        # Lecture seule : ni le magasinier ni l'administrateur ne le réécrivent.
        for user in (self.picker, self.env.user):
            for vals in (
                {"wms_swap_reason": "autre"},
                {"wms_swap_replaced_package_id": False},
                {"wms_swap_user_id": False},
                {"wms_swap_datetime": False},
            ):
                with self.subTest(user=user.login, vals=vals):
                    with self.assertRaises(AccessError):
                        line.with_user(user).write(vals)
        with self.assertRaises(AccessError):
            self.env["stock.move.line"].create(
                {
                    "picking_id": picking.id,
                    "move_id": picking.move_ids.id,
                    "product_id": self.product.id,
                    "location_id": self.shelf.id,
                    "location_dest_id": self.customer_loc.id,
                    "wms_swap_reason": "forgé",
                }
            )
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)

    def test_reserved_pallet_does_not_prompt(self):
        picking = self._outgoing_picking()
        reserved, _other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)
        self._scan(screen, reserved, 10)
        self.assertFalse(screen.wms_swap_required)
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered("barcode_scanned")
        self.assertEqual(line.package_id, reserved)
        self.assertFalse(line.wms_swap_reason)
        self.assertFalse(picking.wms_pallet_swap_line_ids)
        # La palette entamée garde son reste (tâche 105).
        self.assertFalse(line.result_package_id)
        picking.button_validate()
        self.assertEqual(picking.state, "done")
        self.assertEqual(sum(reserved.quant_ids.mapped("quantity")), 20)

    def test_two_replacements_name_two_reserved_pallets(self):
        """Deux palettes libres prises pour deux réservées : chacune remplace
        la sienne, jamais deux fois la même."""
        picking = self._outgoing_picking(20, product=self.product_four)
        reserved = picking.move_line_ids.package_id
        self.assertEqual(len(reserved), 2)
        free = [p.package_id for p in self.four_pallets if p.package_id not in reserved]
        screen = self._scan_screen(picking)
        for package in free:
            self._scan(screen, package, 10)
            screen.wms_swap_reason = "Palette réservée bloquée"
            self.assertTrue(screen.action_confirm(), screen.message)
        swaps = picking.wms_pallet_swap_line_ids
        self.assertEqual(swaps.package_id, free[0] | free[1])
        self.assertEqual(swaps.wms_swap_replaced_package_id, reserved)

    def test_screen_opened_from_the_operation_type_still_requires_a_reason(self):
        """Ouvert depuis le type d'opération, l'écran n'a pas de bon avant la
        confirmation : le refus tient, rien ne s'écrit sans motif.

        En mode guidé (l'écran de sortie installé), rien ne se confirme sans
        bon choisi ; hors mode guidé, le bon n'est trouvé qu'à la confirmation.
        La carte d'un type armé ouvre la liste de ses opérations prêtes ; un
        écran sans bon reste celui ouvert avant l'armement du type.
        """
        self.picking_type_out.barcode_option_group_id.barcode_guided_mode = False
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        self.picking_type_out.wms_scan_required = False
        action = self.picking_type_out.with_user(self.picker).action_barcode_scan()
        self.picking_type_out.wms_scan_required = True
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.picker)
            .browse(action["res_id"])
        )
        self.assertFalse(screen.picking_id)
        # Sans bon, l'écran attend l'emplacement scanné avant la palette.
        screen.location_id = self.shelf
        self._scan(screen, other, 10)
        self.assertFalse(screen.action_confirm())
        self.assertIn(reserved.name, screen.message)
        self.assertNotIn(other, picking.move_line_ids.package_id)
        self.assertFalse(picking.move_line_ids.filtered("barcode_scanned"))
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)

    def test_no_prompt_when_the_scan_is_not_required(self):
        """Le contrôle suit le scan bloquant de la sortie : sans lui, rien ne change."""
        self.picking_type_out.wms_scan_required = False
        picking = self._outgoing_picking()
        _reserved, other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)
        self._scan(screen, other, 10)
        self.assertFalse(screen.wms_swap_required)
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(len(line), 1)
        self.assertFalse(line.wms_swap_reason)

    def test_no_reason_outside_a_3pl_company_even_armed(self):
        """Hors société 3PL, le scan bloquant est sans effet (aide du type) :
        une autre palette se prend comme dans OCA, sans motif ni échange
        enregistré, même sur un type de sortie armé."""
        self.assertTrue(self.picking_type_out.wms_scan_required)
        self.picking_type_out.company_id.wms_3pl = False
        picking = self._outgoing_picking()
        _reserved, other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)
        self._scan(screen, other, 10)
        self.assertFalse(screen.wms_swap_required)
        self.assertFalse(screen.wms_swap_reserved_package_ids)
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(len(line), 1)
        self.assertFalse(line.wms_swap_reason)
        self.assertFalse(line.wms_swap_replaced_package_id)
        self.assertFalse(picking.wms_pallet_swap_line_ids)

    def test_reason_still_required_in_a_3pl_company(self):
        """La même sortie dans la société 3PL demande le motif."""
        self.assertTrue(self.picking_type_out.company_id.wms_3pl)
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)
        self._scan(screen, other, 10)
        self.assertTrue(screen.wms_swap_required)
        self.assertEqual(screen.wms_swap_reserved_package_ids, reserved)
        self.assertFalse(screen.action_confirm())
        self.assertNotIn(other, picking.move_line_ids.package_id)

    def test_other_position_not_followed_outside_a_3pl_company(self):
        """Hors société 3PL, l'écran ne suit pas la palette scannée sur une
        autre position : il reste sur l'emplacement de la ligne, comme OCA."""
        self.picking_type_out.company_id.wms_3pl = False
        picking = self._outgoing_picking()
        _reserved, other = self._reserved_and_other(picking)
        position = self._moved_to_another_position(other)
        screen = self._scan_screen(picking)
        start = screen.location_id
        self.assertNotEqual(start, position)
        screen._barcode_scanned = other.name
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()
        self.assertEqual(screen.location_id, start, "l'écran ne suit pas la palette")
        self.assertFalse(screen.wms_swap_required)

    def test_screen_code_does_not_bypass_the_reason(self):
        """Le code de l'écran s'écrit depuis le client : passé en « réception »
        sur une sortie, il n'exempte pas du motif."""
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)
        screen.picking_type_code = "incoming"
        self._scan(screen, other, 10)
        self.assertTrue(screen.wms_swap_required)
        self.assertFalse(screen.action_confirm())
        self.assertIn(reserved.name, screen.message)
        self.assertNotIn(other, picking.move_line_ids.package_id)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        self.assertTrue(screen.action_confirm(), screen.message)
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)

    def test_incoming_and_internal_pickings_never_prompt(self):
        """Réception et transfert interne, même au scan bloquant : aucun motif."""
        option_group = self.picking_type_out.barcode_option_group_id
        supplier = self.env.ref("stock.stock_location_suppliers")
        for xmlid, source in (
            ("stock.picking_type_internal", self.stock),
            ("stock.picking_type_in", supplier),
        ):
            with self.subTest(picking_type=xmlid):
                picking_type = self.env.ref(xmlid)
                picking_type.write(
                    {
                        "barcode_option_group_id": option_group.id,
                        "wms_scan_required": True,
                    }
                )
                picking = self.env["stock.picking"].create(
                    {
                        "picking_type_id": picking_type.id,
                        "location_id": source.id,
                        "location_dest_id": self.stock.id,
                        "move_ids": [
                            Command.create(
                                {
                                    "product_id": self.product.id,
                                    "product_uom_qty": 10,
                                    "uom_id": self.product.uom_id.id,
                                    "location_id": source.id,
                                    "location_dest_id": self.stock.id,
                                }
                            )
                        ],
                    }
                )
                # wms_reception_valuation, installé à côté, refuse de confirmer
                # une réception sans valeur déclarée.
                if "wms_valeur_declaree" in picking._fields:
                    picking.wms_valeur_declaree = 1000.0
                picking.action_confirm()
                picking.action_assign()
                reserved = picking.move_line_ids.package_id
                other = next(
                    p.package_id for p in self.pallets if p.package_id != reserved
                )
                if picking_type.code == "internal":
                    self.assertTrue(reserved, "le transfert interne réserve une palette")
                screen = self._scan_screen(picking)
                self.assertEqual(screen.picking_type_code, picking_type.code)
                # Une réception lit sinon la palette chez le fournisseur.
                screen.location_id = self.shelf
                self._scan(screen, other, 10)
                self.assertFalse(screen.wms_swap_required)
                self.assertFalse(screen._wms_swap_reserved_packages())

    def test_automatic_confirmation_reason_then_rescan(self):
        """Écran en confirmation automatique : le scan refusé avertit, le
        magasinier saisit le motif puis rescanne la palette, qui passe."""
        self.picking_type_out.barcode_option_group_id.write(
            {"is_manual_confirm": False, "is_manual_qty": False}
        )
        picking = self._outgoing_picking()
        reserved, other = self._reserved_and_other(picking)
        screen = self._scan_screen(picking)

        def scan():
            # Le scan confirme seul : rien à saisir entre la lecture et l'envoi.
            screen._barcode_scanned = other.name
            screen._on_barcode_scanned()
            screen.dummy_on_barcode_scanned()

        scan()
        self.assertIn(reserved.name, screen.message)
        self.assertEqual(screen.package_id, other, "l'écran garde la palette")
        self.assertNotIn(other, picking.move_line_ids.package_id)
        screen.wms_swap_reason = "Palette réservée inaccessible"
        scan()
        line = picking.move_line_ids.filtered(lambda ml: ml.package_id == other)
        self.assertEqual(len(line), 1)
        self.assertEqual(line.wms_swap_reason, "Palette réservée inaccessible")
        self.assertEqual(line.wms_swap_replaced_package_id, reserved)


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestPalletSwapAlertFrench(TransactionCase):
    def test_the_swap_alert_reads_in_french(self):
        # Odoo extrait le terme avec sa balise <strong> : le msgid du catalogue
        # doit la porter, sinon l'avertissement reste en anglais.
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(
            ["wms_scan_enforce"], ["fr_FR"], overwrite=True
        )
        view = self.env.ref(
            "wms_scan_enforce.wms_view_stock_barcodes_read_picking_form_pallet_swap"
        )
        arch = view.with_context(lang="fr_FR").arch_db
        self.assertIn("<strong>Ce n'est pas la palette réservée.</strong>", arch)
        self.assertNotIn("This is not the reserved pallet.", arch)
