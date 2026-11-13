# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Déplacer une palette au scan, sans transfert prévu (tâche 546).

Décision de Rachid du 12 novembre 2026 : depuis l'application Code-barres, le
magasinier scanne une palette, puis une destination interne de son entrepôt,
et enregistre. Un transfert interne de la palette entière est créé et validé,
jugé par toutes les gardes d'un transfert fait au bureau.

Les cas C1 à C5 de la spécification, plus la preuve de scan (I5) et les
transferts prévus laissés tels quels (I6).
"""

from odoo import api
from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

ENTRY = "wms_scan_enforce.stock_barcodes_action_pallet_move"
SCREEN = "wiz.stock.barcodes.read.picking"


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestPalletMoveScan(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.wms_3pl = True
        # Un palier d'approbation refuserait la validation avant les gardes
        # sous test, comme dans test_company_scope.
        cls.env["tier.definition"].search([("model", "=", "stock.picking")]).write(
            {"active": False}
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )
        cls.int_type = cls.warehouse.int_type_id
        cls.int_type.write({"active": True, "wms_scan_required": True})
        stock = cls.warehouse.lot_stock_id
        cls.source, cls.dest, cls.loose = cls.env["stock.location"].create(
            [
                {
                    "name": name,
                    "usage": "internal",
                    "location_id": stock.id,
                    "barcode": barcode,
                }
                for name, barcode in (
                    ("Allée PM", "LOC-PM-SRC"),
                    ("Chambre de préparation PM", "LOC-PM-DST"),
                    ("Vrac PM", "LOC-PM-LOOSE"),
                )
            ]
        )
        cls.category = cls.env["wms.zone.category"].create(
            {"name": "Frais PM (test)", "code": "TEST_PM_FRESH"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Article PM",
                "is_storable": True,
                "tracking": "lot",
                "wms_zone_category_id": cls.category.id,
            }
        )
        cls.lot_1, cls.lot_2 = cls.env["stock.lot"].create(
            [
                {"name": "LOT-PM-1", "product_id": cls.product.id},
                {"name": "LOT-PM-2", "product_id": cls.product.id},
            ]
        )
        cls.owner = cls.env["res.partner"].create({"name": "Client PM"})
        cls.other_client = cls.env["res.partner"].create({"name": "Autre client PM"})
        cls.package = cls._pallet("PAL-PM-1", cls.source, cls.company)
        cls.mover = cls.env["res.users"].create(
            {
                "name": "Magasinier PM",
                "login": "magasinier.pm",
                "company_id": cls.company.id,
                "company_ids": [Command.set(cls.company.ids)],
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

    @classmethod
    def _pallet(cls, name, location, company):
        """Une palette de deux lots du même client : 30 + 20 cartons."""
        package = cls.env["stock.package"].create(
            {"name": name, "company_id": company.id}
        )
        quants = cls.env["stock.quant"].with_context(
            allowed_company_ids=(company | cls.company).ids
        )
        for lot, qty in ((cls.lot_1, 30.0), (cls.lot_2, 20.0)):
            quants._update_available_quantity(
                cls.product,
                location,
                qty,
                lot_id=lot,
                package_id=package,
                owner_id=cls.owner,
            )
        return package

    # ------------------------------------------------------------------
    # Le geste du magasinier
    # ------------------------------------------------------------------
    def _screen(self, user=None):
        """L'écran ouvert par l'entrée « Move a pallet » de l'application."""
        user = user or self.mover
        action = self.env.ref(ENTRY).with_user(user).open_action()
        self.assertEqual(action["res_model"], SCREEN)
        return self.env[SCREEN].with_user(user).browse(action["res_id"])

    def _read(self, screen, barcode):
        """Lire un code, comme le fait le client web."""
        screen._barcode_scanned = barcode
        screen._on_barcode_scanned()
        screen.dummy_on_barcode_scanned()

    def _scan(self, screen, package, location):
        self._read(screen, package.name)
        self.assertEqual(screen.package_id, package, screen.message)
        self._read(screen, location.barcode)
        self.assertEqual(screen.location_dest_id, location, screen.message)

    def _moves_of(self, package):
        return self.env["stock.picking"].search(
            [
                ("picking_type_id", "=", self.int_type.id),
                ("move_line_ids.package_id", "=", package.id),
            ]
        )

    def _assert_not_moved(self, package=None):
        package = package or self.package
        self.assertFalse(self._moves_of(package).filtered(lambda p: p.state == "done"))
        self.assertEqual(package.quant_ids.location_id, self.source)

    # ------------------------------------------------------------------
    # C1 — le déplacement
    # ------------------------------------------------------------------
    def test_c1_scan_pallet_then_destination_moves_the_whole_pallet(self):
        screen = self._screen()
        self._scan(screen, self.package, self.dest)

        self.assertTrue(screen.action_confirm(), screen.message)

        picking = self._moves_of(self.package)
        self.assertEqual(len(picking), 1)
        self.assertRecordValues(
            picking,
            [
                {
                    "state": "done",
                    "picking_type_id": self.int_type.id,
                    "location_id": self.source.id,
                    "location_dest_id": self.dest.id,
                }
            ],
        )
        quants = self.package.quant_ids.filtered(lambda quant: quant.quantity > 0)
        self.assertEqual(quants.location_id, self.dest)
        self.assertEqual(quants.owner_id, self.owner)
        self.assertEqual(
            sorted((quant.lot_id.name, quant.quantity) for quant in quants),
            [("LOT-PM-1", 30.0), ("LOT-PM-2", 20.0)],
        )
        # La preuve du scan est celle du rangement armé.
        self.assertEqual(picking.move_line_ids.wms_scan_package_id, self.package)
        self.assertEqual(picking.move_line_ids.wms_scan_location_dest_id, self.dest)
        self.assertIn(picking.name, screen.message)
        # L'écran est prêt pour la palette suivante.
        self.assertFalse(screen.package_id)
        self.assertFalse(screen.wms_scanned_package_id)

    def test_i6_planned_internal_transfer_is_left_as_it_is(self):
        """Un transfert interne prévu et réservé du même article ne reçoit
        rien : la palette part sur son propre transfert."""
        self.env["stock.quant"]._update_available_quantity(
            self.product, self.loose, 5.0, lot_id=self.lot_1, owner_id=self.owner
        )
        planned = self.env["stock.picking"].create(
            {
                "picking_type_id": self.int_type.id,
                "location_id": self.loose.id,
                "location_dest_id": self.dest.id,
                "owner_id": self.owner.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 5.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.loose.id,
                            "location_dest_id": self.dest.id,
                        }
                    )
                ],
            }
        )
        planned.action_confirm()
        planned.action_assign()
        self.assertEqual(planned.state, "assigned")
        before = planned.move_line_ids.read(["quantity", "package_id", "location_id"])

        screen = self._screen()
        self._scan(screen, self.package, self.dest)
        self.assertTrue(screen.action_confirm(), screen.message)

        self.assertEqual(planned.state, "assigned")
        self.assertEqual(
            planned.move_line_ids.read(["quantity", "package_id", "location_id"]),
            before,
        )
        self.assertNotIn(planned, self._moves_of(self.package))

    # ------------------------------------------------------------------
    # C2 — une zone interdite
    # ------------------------------------------------------------------
    def test_c2_destination_in_a_forbidden_zone_is_refused_as_at_the_desk(self):
        frozen = self.env["wms.zone.category"].create(
            {
                "name": "Froid négatif PM (test)",
                "code": "TEST_PM_FROZEN",
                "incompatible_category_ids": [Command.set(self.category.ids)],
            }
        )
        self.dest.wms_zone_category_id = frozen
        self.addCleanup(self._delete_committed_refusals)
        screen = self._screen()
        self._scan(screen, self.package, self.dest)

        self.assertFalse(screen.action_confirm())

        self.assertIn("incompatible", screen.message)
        self.assertIn(self.product.display_name, screen.message)
        self._assert_not_moved()

    def _delete_committed_refusals(self):
        """La trace d'un refus de zone part par sa propre transaction
        (``wms.zone.refusal._wms_log_refusal``) : elle est effacée par le même
        chemin."""
        with self.registry.cursor() as cr:
            env = api.Environment(cr, api.SUPERUSER_ID, {})
            env["wms.zone.refusal"].search(
                [("product_id", "=", self.product.id)]
            ).unlink()

    # ------------------------------------------------------------------
    # C3 — une palette réservée ailleurs
    # ------------------------------------------------------------------
    def test_c3_pallet_reserved_on_an_exit_is_refused_naming_the_exit(self):
        customers = self.env.ref("stock.stock_location_customers")
        exit_picking = self.env["stock.picking"].create(
            {
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.source.id,
                "location_dest_id": customers.id,
                "partner_id": self.owner.id,
                "owner_id": self.owner.id,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 50.0,
                            "uom_id": self.product.uom_id.id,
                            "location_id": self.source.id,
                            "location_dest_id": customers.id,
                        }
                    )
                ],
            }
        )
        exit_picking.action_confirm()
        exit_picking.action_assign()
        self.assertEqual(exit_picking.move_line_ids.package_id, self.package)

        screen = self._screen()
        self._scan(screen, self.package, self.dest)

        self.assertFalse(screen.action_confirm())

        self.assertIn(exit_picking.name, screen.message)
        self._assert_not_moved()
        self.assertEqual(exit_picking.move_line_ids.package_id, self.package)

    # ------------------------------------------------------------------
    # C4 — les droits
    # ------------------------------------------------------------------
    def test_c4_user_without_the_right_to_validate_a_transfer_is_refused(self):
        clerk = self.env["res.users"].create(
            {
                "name": "Employé sans stock PM",
                "login": "employe.pm",
                "company_id": self.company.id,
                "company_ids": [Command.set(self.company.ids)],
                "group_ids": [Command.set([self.env.ref("base.group_user").id])],
            }
        )
        with self.assertRaises(AccessError):
            self.env.ref(ENTRY).with_user(clerk).open_action()
        with self.assertRaises(AccessError):
            self.env[SCREEN].with_user(clerk)._wms_open_pallet_move()
        self._assert_not_moved()

    # ------------------------------------------------------------------
    # C5 — un autre client, une autre société
    # ------------------------------------------------------------------
    def test_c5_pallet_of_another_company_is_refused(self):
        company_b = self.env["res.company"].create({"name": "Société B PM"})
        warehouse_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        )
        package_b = self._pallet("PAL-PM-B", warehouse_b.lot_stock_id, company_b)
        screen = self._screen()
        self._read(screen, package_b.name)
        # Le magasinier ne voit pas le stock d'une société qui n'est pas la
        # sienne : la palette n'est pas lue.
        self.assertFalse(screen.package_id)
        # Posée sur l'écran par un appel direct, elle est refusée à
        # l'enregistrement.
        screen.write({"package_id": package_b.id, "location_dest_id": self.dest.id})

        self.assertFalse(screen.action_confirm())

        self.assertIn(package_b.name, screen.message)
        self.assertFalse(self._moves_of(package_b))
        self.assertEqual(
            package_b.sudo().quant_ids.location_id, warehouse_b.lot_stock_id
        )

    def test_c5_each_line_keeps_its_own_owner_on_a_mixed_pallet(self):
        """Une palette qui mêle le stock d'un client et du stock sans
        propriétaire : chaque ligne et chaque quant gardent le leur. Le
        propriétaire du transfert, qu'Odoo réécrit sur toutes les lignes à la
        validation, n'est pas posé."""
        package = self.env["stock.package"].create({"name": "PAL-PM-MIXED"})
        quants = self.env["stock.quant"]
        quants._update_available_quantity(
            self.product,
            self.source,
            30.0,
            lot_id=self.lot_1,
            package_id=package,
            owner_id=self.owner,
        )
        quants._update_available_quantity(
            self.product, self.source, 20.0, lot_id=self.lot_2, package_id=package
        )
        screen = self._screen()
        self._scan(screen, package, self.dest)

        self.assertTrue(screen.action_confirm(), screen.message)

        picking = self._moves_of(package)
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.owner_id)
        self.assertEqual(
            sorted(
                (line.lot_id.name, line.owner_id.name or "")
                for line in picking.move_line_ids
            ),
            [("LOT-PM-1", self.owner.name), ("LOT-PM-2", "")],
        )
        moved = package.quant_ids.filtered(lambda quant: quant.quantity > 0)
        self.assertEqual(moved.location_id, self.dest)
        self.assertEqual(
            sorted(
                (quant.lot_id.name, quant.owner_id.name or "", quant.quantity)
                for quant in moved
            ),
            [("LOT-PM-1", self.owner.name, 30.0), ("LOT-PM-2", "", 20.0)],
        )

    def test_c5_pallet_partly_in_another_company_is_refused(self):
        """Tout ce que le transfert déplacerait est jugé : une palette dont une
        part est dans une autre société n'est pas déplacée en partie."""
        company_b = self.env["res.company"].create({"name": "Société D PM"})
        warehouse_b = self.env["stock.warehouse"].search(
            [("company_id", "=", company_b.id)], limit=1
        )
        package = self.env["stock.package"].create({"name": "PAL-PM-SPLIT"})
        quants = self.env["stock.quant"].with_context(
            allowed_company_ids=(company_b | self.company).ids
        )
        quants._update_available_quantity(
            self.product,
            self.source,
            30.0,
            lot_id=self.lot_1,
            package_id=package,
            owner_id=self.owner,
        )
        quants._update_available_quantity(
            self.product,
            warehouse_b.lot_stock_id,
            20.0,
            lot_id=self.lot_2,
            package_id=package,
            owner_id=self.owner,
        )
        screen = self._screen()
        self._scan(screen, package, self.dest)

        self.assertFalse(screen.action_confirm())

        self.assertIn("another company", screen.message)
        self.assertFalse(self._moves_of(package))
        self.assertEqual(
            package.sudo().quant_ids.location_id,
            self.source | warehouse_b.lot_stock_id,
        )

    def test_pallet_partly_outside_internal_locations_is_refused(self):
        """Une part de la palette hors des emplacements internes : le
        transfert l'emporterait avec le reste, il est refusé."""
        package = self.env["stock.package"].create({"name": "PAL-PM-OUT"})
        quants = self.env["stock.quant"]
        quants._update_available_quantity(
            self.product,
            self.source,
            30.0,
            lot_id=self.lot_1,
            package_id=package,
            owner_id=self.owner,
        )
        quants._update_available_quantity(
            self.product,
            self.env.ref("stock.stock_location_customers"),
            20.0,
            lot_id=self.lot_2,
            package_id=package,
            owner_id=self.owner,
        )
        screen = self._screen()
        self._scan(screen, package, self.dest)

        self.assertFalse(screen.action_confirm())

        self.assertIn(package.name, screen.message)
        self.assertIn("internal operation type", screen.message)
        self.assertFalse(self._moves_of(package))

    def test_c5_destination_reserved_to_another_client_is_refused(self):
        if "wms_reserved_owner_id" not in self.env["stock.location"]._fields:
            self.skipTest("wms_location_engine holds the client reservation")
        self.dest.wms_reserved_owner_id = self.other_client
        screen = self._screen()
        self._scan(screen, self.package, self.dest)

        self.assertFalse(screen.action_confirm())

        self.assertIn(self.other_client.name, screen.message)
        self._assert_not_moved()

    # ------------------------------------------------------------------
    # I3 et I5 — palette vide, destination saisie
    # ------------------------------------------------------------------
    def test_i3_pallet_without_stock_is_refused(self):
        empty = self.env["stock.package"].create({"name": "PAL-PM-EMPTY"})
        screen = self._screen()
        # Une palette vide n'est pas lue : ``stock_barcodes`` lit une palette
        # par son stock.
        self._read(screen, empty.name)
        self.assertFalse(screen.package_id)
        # Posée sur l'écran par un appel direct, elle est refusée à
        # l'enregistrement. Le code lu en dernier reste sur l'écran, qui y
        # écrit le refus (sans lui, ``stock_barcodes`` le notifie).
        screen.write(
            {
                "package_id": empty.id,
                "location_dest_id": self.dest.id,
                "barcode": empty.name,
            }
        )

        self.assertFalse(screen.action_confirm())

        self.assertIn(empty.name, screen.message)
        self.assertFalse(self._moves_of(empty))

    def test_i5_destination_typed_instead_of_scanned_is_refused(self):
        screen = self._screen()
        self._read(screen, self.package.name)
        screen.manual_entry = True
        screen.location_dest_id = self.dest

        self.assertFalse(screen.action_confirm())

        self.assertIn(self.package.name, screen.message)
        self._assert_not_moved()

    def test_destination_outside_the_pallet_warehouse_is_refused(self):
        """Un autre entrepôt de la même société : la palette y irait par un
        transfert entre entrepôts, pas par ce déplacement."""
        other = self.env["stock.warehouse"].create(
            {"name": "Entrepôt relais PM", "code": "PMR"}
        )
        foreign = self.env["stock.location"].create(
            {
                "name": "Quai relais PM",
                "usage": "internal",
                "location_id": other.lot_stock_id.id,
                "barcode": "LOC-PM-OTHER-WH",
            }
        )
        screen = self._screen()
        self._scan(screen, self.package, foreign)

        self.assertFalse(screen.action_confirm())

        self.assertIn(self.warehouse.name, screen.message)
        self._assert_not_moved()
