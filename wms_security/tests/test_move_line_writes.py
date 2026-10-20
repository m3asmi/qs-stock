# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Une ligne de mouvement ne s'écrit que par un utilisateur du stock
(décision du 16 octobre 2026).

Odoo donne à tout utilisateur interne l'écriture des lignes de mouvement : un
profil de lecture (ADV, qualité) changerait sinon une quantité faite, un scan
ou un lot par appel direct.
"""

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, new_test_user

MESSAGE = "Only a stock user"


class TestMoveLineWrites(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.office = new_test_user(cls.env, login="bureau_lignes", groups="base.group_user")
        cls.storekeeper = new_test_user(
            cls.env, login="magasinier_lignes", groups="stock.group_stock_user"
        )
        vals = {"name": "Article lignes", "is_storable": True}
        # `wms_onssa_ma`, quand il est installé, exige la catégorie sanitaire de
        # toute marchandise stockable.
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"]
                .create({"name": "Catégorie lignes", "code": "LIGNES_TEST"})
                .id
            )
        cls.product = cls.env["product.product"].create(vals)
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.customers = cls.env.ref("stock.stock_location_customers")
        cls.client = cls.env["res.partner"].create({"name": "Client lignes"})
        cls.env["stock.quant"]._update_available_quantity(
            cls.product, cls.stock, 10.0, owner_id=cls.client
        )
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": cls.env.ref("stock.picking_type_out").id,
                "location_id": cls.stock.id,
                "location_dest_id": cls.customers.id,
                "partner_id": cls.client.id,
                "owner_id": cls.client.id,
            }
        )
        cls.move = cls.env["stock.move"].create(
            {
                "picking_id": cls.picking.id,
                "product_id": cls.product.id,
                "uom_id": cls.product.uom_id.id,
                "product_uom_qty": 4.0,
                "location_id": cls.stock.id,
                "location_dest_id": cls.customers.id,
            }
        )
        cls.picking.action_confirm()
        cls.picking.action_assign()
        cls.line = cls.move.move_line_ids
        cls.line.ensure_one()

    def _line_vals(self):
        return {
            "move_id": self.move.id,
            "picking_id": self.picking.id,
            "product_id": self.product.id,
            "location_id": self.stock.id,
            "location_dest_id": self.customers.id,
            "quantity": 1.0,
        }

    def test_office_user_cannot_change_a_line(self):
        for vals in ({"quantity": 1.0}, {"barcode_scanned": False}, {"lot_name": "X"}):
            with self.assertRaisesRegex(AccessError, MESSAGE):
                self.line.with_user(self.office).write(vals)
        self.assertEqual(self.line.quantity, 4.0)

    def test_office_user_cannot_create_or_delete_a_line(self):
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self.env["stock.move.line"].with_user(self.office).create(self._line_vals())
        with self.assertRaisesRegex(AccessError, MESSAGE):
            self.line.with_user(self.office).unlink()
        self.assertTrue(self.line.exists())

    def test_stock_user_and_sudo_code_change_lines_as_before(self):
        self.line.with_user(self.storekeeper).write({"quantity": 3.0})
        self.assertEqual(self.line.quantity, 3.0)
        self.line.with_user(self.office).sudo().write({"quantity": 2.0})
        self.assertEqual(self.line.quantity, 2.0)


DONE_MESSAGE = "Only a stock manager"


class TestDoneMoveLineCorrection(TransactionCase):
    """Une ligne faite ne se corrige que par un responsable du stock
    (décision du 18 octobre 2026).

    Odoo réécrit les quants quand une ligne faite change d'emplacement, de
    quantité, de lot, de colis ou de propriétaire ; l'écran ne le permet
    qu'après « Déverrouiller », bouton réservé au responsable, mais l'ORM ne
    vérifie rien. Un opérateur déplacerait sinon du stock fait par appel
    direct, sans scan ni contrôle de zone.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.storekeeper = new_test_user(
            cls.env, login="magasinier_fait", groups="stock.group_stock_user"
        )
        cls.manager = new_test_user(
            cls.env, login="responsable_fait", groups="stock.group_stock_manager"
        )
        vals = {"name": "Article fait", "is_storable": True}
        if "wms_zone_category_id" in cls.env["product.product"]._fields:
            vals["wms_zone_category_id"] = (
                cls.env["wms.zone.category"]
                .create({"name": "Catégorie fait", "code": "FAIT_TEST"})
                .id
            )
        cls.product = cls.env["product.product"].create(vals)
        cls.stock = cls.env.ref("stock.stock_location_stock")
        cls.bin, cls.other_bin = cls.env["stock.location"].create(
            [
                {"name": name, "usage": "internal", "location_id": cls.stock.id}
                for name in ("Alvéole F1", "Alvéole F2")
            ]
        )
        cls.env["stock.quant"]._update_available_quantity(cls.product, cls.stock, 10.0)
        picking_type = cls.env.ref("stock.picking_type_internal")
        # `wms_scan_enforce`, quand il est installé, n'arme que la sortie ; une
        # couche client pourrait armer le type interne.
        if "wms_scan_required" in picking_type._fields:
            picking_type.wms_scan_required = False
        cls.picking = cls.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": cls.stock.id,
                "location_dest_id": cls.bin.id,
            }
        )
        cls.move = cls.env["stock.move"].create(
            {
                "picking_id": cls.picking.id,
                "product_id": cls.product.id,
                "uom_id": cls.product.uom_id.id,
                "product_uom_qty": 4.0,
                "location_id": cls.stock.id,
                "location_dest_id": cls.bin.id,
            }
        )
        cls.picking.action_confirm()
        cls.picking.action_assign()
        cls.move.move_line_ids.location_dest_id = cls.bin
        cls.move.picked = True
        cls.picking.button_validate()
        cls.line = cls.move.move_line_ids
        cls.line.ensure_one()
        assert cls.line.state == "done"

    def _qty(self, location):
        return self.env["stock.quant"]._get_available_quantity(self.product, location)

    def test_stock_user_cannot_move_a_done_line(self):
        for vals in (
            {"location_dest_id": self.other_bin.id},
            {"location_id": self.other_bin.id},
            {"quantity": 1.0},
            {"owner_id": self.storekeeper.partner_id.id},
            {"result_package_id": self.env["stock.package"].create({"name": "F-PACK"}).id},
        ):
            with self.assertRaisesRegex(AccessError, DONE_MESSAGE):
                self.line.with_user(self.storekeeper).write(vals)
        self.assertEqual(self.line.location_dest_id, self.bin)
        self.assertEqual(self.line.quantity, 4.0)
        self.assertEqual(self._qty(self.bin), 4.0)
        self.assertEqual(self._qty(self.other_bin), 0.0)

    def test_stock_user_cannot_add_a_line_to_a_done_move(self):
        """Par le mouvement, par un défaut du contexte, ou sur le bon fait,
        où le cœur crée lui-même un mouvement fait."""
        Line = self.env["stock.move.line"].with_user(self.storekeeper)
        vals = {
            "company_id": self.picking.company_id.id,
            "product_id": self.product.id,
            "location_id": self.stock.id,
            "location_dest_id": self.other_bin.id,
            "quantity": 1.0,
        }
        for model, extra in (
            (Line, {"move_id": self.move.id, "picking_id": self.picking.id}),
            (Line.with_context(default_move_id=self.move.id), {}),
            (Line, {"picking_id": self.picking.id}),
        ):
            with self.assertRaisesRegex(AccessError, DONE_MESSAGE):
                model.create({**vals, **extra})
        self.assertEqual(self._qty(self.other_bin), 0.0)
        self.assertEqual(self.picking.move_ids, self.move)

    def test_stock_user_cannot_detach_a_done_line(self):
        """Détachée de son mouvement, la ligne perdrait l'état fait, et sa
        suppression serait permise."""
        for vals in ({"move_id": False}, {"state": "draft"}):
            with self.assertRaisesRegex(AccessError, DONE_MESSAGE):
                self.line.with_user(self.storekeeper).write(vals)
        self.assertEqual(self.line.state, "done")

    def test_stock_user_cannot_reopen_a_done_move(self):
        """Remis en brouillon, le mouvement laisserait corriger ses lignes."""
        for state in ("draft", "assigned", "cancel"):
            with self.assertRaisesRegex(AccessError, DONE_MESSAGE):
                self.move.with_user(self.storekeeper).write({"state": state})
        self.assertEqual(self.move.state, "done")
        self.assertEqual(self.line.state, "done")

    def test_public_paths_do_not_reopen_a_done_move(self):
        """L'annulation et la déréservation laissent le mouvement fait."""
        picking = self.picking.with_user(self.storekeeper)
        with self.assertRaises(UserError):
            picking.action_cancel()
        picking.do_unreserve()
        self.assertEqual(self.move.state, "done")
        self.assertEqual(self._qty(self.bin), 4.0)

    def _other_picking(self):
        return self.env["stock.picking"].create(
            {
                "picking_type_id": self.picking.picking_type_id.id,
                "location_id": self.stock.id,
                "location_dest_id": self.bin.id,
            }
        )

    def test_stock_user_cannot_move_a_done_move_to_another_transfer(self):
        """Déplacé, le mouvement fait réécrirait l'historique de son bon."""
        for picking in (self._other_picking(), self.env["stock.picking"]):
            with self.assertRaisesRegex(AccessError, "Only a stock manager can move"):
                self.move.with_user(self.storekeeper).write({"picking_id": picking.id})
        self.assertEqual(self.move.picking_id, self.picking)

    def test_stock_user_rewrites_the_same_transfer_of_a_done_move(self):
        self.move.with_user(self.storekeeper).write({"picking_id": self.picking.id})
        self.assertEqual(self.move.picking_id, self.picking)

    def test_stock_user_moves_an_open_move_to_another_transfer(self):
        move = self.env["stock.move"].create(
            {
                "picking_id": self._other_picking().id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 1.0,
                "location_id": self.stock.id,
                "location_dest_id": self.bin.id,
            }
        )
        target = self._other_picking()
        move.with_user(self.storekeeper).write({"picking_id": target.id})
        self.assertEqual(move.picking_id, target)
        move._action_confirm()
        move._action_assign()
        self.assertEqual(move.state, "assigned")
        target = self._other_picking()
        move.with_user(self.storekeeper).write({"picking_id": target.id})
        self.assertEqual(move.picking_id, target)

    def test_stock_manager_moves_a_done_move_to_another_transfer(self):
        target = self._other_picking()
        self.move.with_user(self.manager).write({"picking_id": target.id})
        self.assertEqual(self.move.picking_id, target)

    def test_stock_user_cannot_move_a_done_line_to_another_transfer(self):
        """La ligne faite quitterait le bon de son mouvement : par la ligne,
        ou par le bon qui la rattache."""
        other = self._other_picking().with_user(self.storekeeper)
        line = self.line.with_user(self.storekeeper)
        for attempt in (
            lambda: line.write({"picking_id": other.id}),
            lambda: line.write({"picking_id": False}),
            lambda: other.write({"move_line_ids": [Command.link(line.id)]}),
        ):
            with self.assertRaisesRegex(AccessError, "Only a stock manager can move"):
                attempt()
        self.assertEqual(self.line.picking_id, self.picking)
        self.assertEqual(self.move.picking_id, self.picking)

    def test_stock_user_rewrites_the_same_transfer_of_a_done_line(self):
        self.line.with_user(self.storekeeper).write({"picking_id": self.picking.id})
        self.assertEqual(self.line.picking_id, self.picking)

    def test_stock_user_moves_an_open_line_to_another_transfer(self):
        move = self.env["stock.move"].create(
            {
                "picking_id": self._other_picking().id,
                "product_id": self.product.id,
                "uom_id": self.product.uom_id.id,
                "product_uom_qty": 1.0,
                "location_id": self.stock.id,
                "location_dest_id": self.bin.id,
            }
        )
        move._action_confirm()
        move._action_assign()
        line = move.move_line_ids
        line.ensure_one()
        target = self._other_picking()
        line.with_user(self.storekeeper).write({"picking_id": target.id})
        self.assertEqual(line.picking_id, target)

    def test_stock_manager_moves_a_done_line_to_another_transfer(self):
        target = self._other_picking()
        self.line.with_user(self.manager).write({"picking_id": target.id})
        self.assertEqual(self.line.picking_id, target)

    def test_stock_manager_may_change_a_done_move_state(self):
        self.move.with_user(self.manager).write({"state": "assigned"})
        self.assertEqual(self.move.state, "assigned")

    def test_stock_user_cannot_attach_a_line_to_a_done_move(self):
        """Rattachée à un mouvement fait, la ligne entrerait dans l'historique
        sans que le stock bouge."""
        loose = self.env["stock.move.line"].create(
            {
                "company_id": self.picking.company_id.id,
                "product_id": self.product.id,
                "location_id": self.stock.id,
                "location_dest_id": self.other_bin.id,
                "quantity": 1.0,
            }
        )
        with self.assertRaisesRegex(AccessError, DONE_MESSAGE):
            loose.with_user(self.storekeeper).write({"move_id": self.move.id})
        self.assertFalse(loose.move_id)

    def test_stock_user_keeps_unchanged_quantity_and_other_fields(self):
        """Une quantité réécrite à l'identique ne touche pas les quants."""
        self.line.with_user(self.storekeeper).write({"quantity": 4.0})
        self.assertEqual(self._qty(self.bin), 4.0)

    def test_stock_manager_and_sudo_correct_a_done_line(self):
        self.line.with_user(self.manager).write({"location_dest_id": self.other_bin.id})
        self.assertEqual(self._qty(self.other_bin), 4.0)
        self.assertEqual(self._qty(self.bin), 0.0)
        self.line.with_user(self.storekeeper).sudo().write({"quantity": 3.0})
        self.assertEqual(self._qty(self.other_bin), 3.0)
