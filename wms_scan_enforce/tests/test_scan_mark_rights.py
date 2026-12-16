# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Un scan se pose par l'écran de scan seul (4 novembre 2026).

Tout utilisateur interne écrit les lignes de mouvement (droit natif d'Odoo) ;
seul un utilisateur du stock en écrit une (16 octobre 2026). La marque
« scannée » (``barcode_scanned``, ou l'état ``done_forced``) ne se pose que par
l'écran de scan, ou par du code en sudo : un utilisateur du stock qui l'écrit
par le serveur contournerait la règle « une palette ne sort que scannée ».
"""

import importlib.util
from pathlib import Path

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wms_outbound_request.tests.common import HEADER, OutboundRequestCase
from odoo.addons.wms_scan_enforce.models.stock_move_line import with_scan_mark_guard

MIGRATION = Path(__file__).parents[1] / "migrations" / "20.0.2.7.0" / "post-migrate.py"


@tagged("post_install", "-at_install", "wms_scan_enforce")
class TestScanMarkRights(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Un profil de lecture du stock (comme l'ADV ou la qualité d'un client) :
        # il lit transferts et mouvements, sans rôle de stock. Sans ces lectures,
        # le refus viendrait du droit natif, pas de la garde testée.
        reader = cls.env["res.groups"].create({"name": "Stock reader (scan rights)"})
        cls.env["ir.access"].create(
            [
                {
                    "name": f"scan rights reader {model}",
                    "model_id": cls.env["ir.model"]._get_id(model),
                    "group_id": reader.id,
                    "operation": "r",
                }
                for model in ("stock.picking", "stock.move")
            ]
        )
        cls.office_user = cls.env["res.users"].create(
            {
                "name": "Office",
                "login": "office@scan-rights.test",
                "group_ids": [
                    Command.set([cls.env.ref("base.group_user").id, reader.id])
                ],
            }
        )
        cls.cariste = cls.env["res.users"].create(
            {
                "name": "Cariste",
                "login": "cariste@scan-rights.test",
                "group_ids": [
                    Command.set([cls.env.ref("wms_security.group_cariste").id])
                ],
            }
        )
        cls.manager = cls.env["res.users"].create(
            {
                "name": "Stock manager",
                "login": "manager@scan-rights.test",
                "group_ids": [
                    Command.set([cls.env.ref("stock.group_stock_manager").id])
                ],
            }
        )

    def setUp(self):
        super().setUp()
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        self.picking = request.action_generate_picking()
        self.picking.action_assign()
        self.line = self.picking.move_line_ids[:1]
        self.assertTrue(self.line)
        self.assertFalse(self.office_user.has_group("stock.group_stock_user"))

    def test_internal_user_without_stock_role_cannot_mark_a_scan(self):
        for vals in ({"barcode_scanned": True}, {"barcode_scan_state": "done"}):
            with self.assertRaisesRegex(AccessError, "Only a stock user"):
                self.line.with_user(self.office_user).write(vals)
        self.assertFalse(self.line.barcode_scanned)
        self.assertFalse(self.picking.wms_first_scan_datetime)

    def test_internal_user_without_stock_role_cannot_create_a_scanned_line(self):
        vals = {
            "picking_id": self.picking.id,
            "move_id": self.line.move_id.id,
            "product_id": self.line.product_id.id,
            "location_id": self.line.location_id.id,
            "location_dest_id": self.line.location_dest_id.id,
            "quantity": 1,
            "barcode_scanned": True,
        }
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            self.env["stock.move.line"].with_user(self.office_user).create(vals)
        del vals["barcode_scanned"]
        with self.assertRaisesRegex(AccessError, "Only a stock user"):
            self.env["stock.move.line"].with_user(self.office_user).with_context(
                default_barcode_scanned=True
            ).create(vals)
        self.assertFalse(self.picking.wms_first_scan_datetime)

    def test_stock_users_cannot_mark_a_scan_outside_the_screen(self):
        # Un contexte envoyé par le client ne porte pas la permission de l'écran.
        forged = {"_wms_scan_enforce_scan_mark_guard": True}
        for user in (self.cariste, self.manager):
            for vals in (
                {"barcode_scanned": True},
                {"barcode_scan_state": "done_forced"},
            ):
                for line in (self.line, self.line.with_context(**forged)):
                    with self.assertRaisesRegex(AccessError, "scan screen"):
                        line.with_user(user).write(vals)
        self.assertFalse(self.line.barcode_scanned)
        self.assertNotEqual(self.line.barcode_scan_state, "done_forced")
        self.assertFalse(self.picking.wms_first_scan_datetime)

    def test_stock_user_cannot_create_a_scanned_line_outside_the_screen(self):
        vals = {
            "picking_id": self.picking.id,
            "move_id": self.line.move_id.id,
            "product_id": self.line.product_id.id,
            "location_id": self.line.location_id.id,
            "location_dest_id": self.line.location_dest_id.id,
            "quantity": 1,
        }
        for user in (self.cariste, self.manager):
            lines = self.env["stock.move.line"].with_user(user)
            for mark in (
                {"barcode_scanned": True},
                {"barcode_scan_state": "done_forced"},
            ):
                with self.assertRaisesRegex(AccessError, "scan screen"):
                    lines.create(dict(vals, **mark))
            with self.assertRaisesRegex(AccessError, "scan screen"):
                lines.with_context(default_barcode_scanned=True).create(vals)
        self.assertEqual(self.picking.move_line_ids, self.line)
        self.assertFalse(self.picking.wms_first_scan_datetime)

    def test_a_caught_refusal_leaves_no_mark(self):
        """Un appelant serveur qui intercepte le refus ne garde rien : ni la
        marque écrite, ni la ligne créée. Sans ``assertRaises``, qui poserait
        son propre point de sauvegarde."""
        vals = {
            "picking_id": self.picking.id,
            "move_id": self.line.move_id.id,
            "product_id": self.line.product_id.id,
            "location_id": self.line.location_id.id,
            "location_dest_id": self.line.location_dest_id.id,
            "quantity": 1,
            "barcode_scanned": True,
        }
        refused = 0
        for user in (self.cariste, self.manager):
            try:
                self.line.with_user(user).write({"barcode_scanned": True})
            except AccessError:
                refused += 1
            try:
                self.env["stock.move.line"].with_user(user).create(vals)
            except AccessError:
                refused += 1
        self.assertEqual(refused, 4)
        self.env.invalidate_all()
        self.assertFalse(self.line.barcode_scanned)
        self.assertEqual(self.picking.move_line_ids, self.line)
        self.assertFalse(self.picking.wms_first_scan_datetime)

    def test_a_screen_card_marks_only_the_lines_of_its_screen(self):
        """La carte « terminée » de l'écran marque les lignes du bon de son
        écran ; montée par le serveur sur la ligne d'un autre bon, elle est
        refusée et ne marque rien, ni par « terminée », ni par « + N »."""
        # Alpha a 200 cartons de A : la seconde demande en trouve encore.
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        other = request.action_generate_picking()
        other.action_assign()
        foreign = other.move_line_ids[:1]
        self.assertTrue(foreign)
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create({"wiz_barcode_id": screen.id, "line_ids": foreign.ids})
        with self.assertRaisesRegex(AccessError, "scan screen"):
            card.action_todo_next()
        self.assertNotEqual(foreign.barcode_scan_state, "done_forced")
        card = cards.create(
            {
                "wiz_barcode_id": screen.id,
                "stock_move_ids": foreign.move_id.ids,
                "line_ids": foreign.ids,
                "product_id": foreign.product_id.id,
                "uom_id": foreign.product_id.uom_id.id,
                "product_uom_qty": foreign.quantity,
            }
        )
        # Refusé par la garde de propriété de la carte, avant la règle du
        # « + N » d'une sortie armée (UserError), qui ne prouverait pas la garde.
        with self.assertRaises(AccessError):
            card.operation_quantities()
        self.assertFalse(foreign.barcode_scanned)

    def test_an_empty_card_on_another_transfer_is_refused(self):
        """Une carte sans ligne, montée sur le mouvement d'un autre bon, est
        refusée d'emblée, au responsable aussi : « terminée » en attente
        supprimerait sinon les réservations de cet autre bon (décision du lead
        du 04/11/2026)."""
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        other = request.action_generate_picking()
        other.action_assign()
        reserved = other.move_line_ids
        self.assertTrue(reserved)
        backorder_action = other.move_ids.barcode_backorder_action
        for user in (self.cariste, self.manager):
            screen, cards = self._screen_and_cards(user)
            card = cards.create(
                {
                    "wiz_barcode_id": screen.id,
                    "stock_move_ids": other.move_ids.ids,
                    "product_id": other.move_ids.product_id.id,
                    "uom_id": other.move_ids.uom_id.id,
                    "product_uom_qty": other.move_ids.product_uom_qty,
                }
            )
            with self.assertRaisesRegex(AccessError, "scan screen"):
                card.with_context(barcode_backorder_action="pending").action_todo_next()
        self.assertEqual(other.move_line_ids, reserved)
        self.assertEqual(other.move_ids.barcode_backorder_action, backorder_action)

    def test_resetting_a_card_with_another_transfers_line_is_refused(self):
        """La remise à zéro d'une carte qui porte la ligne d'un autre bon est
        refusée, comme « terminée » et « + N » : la quantité prélevée de cette
        ligne ne bouge pas (relecture 29, décision du lead du 04/11/2026)."""
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        other = request.action_generate_picking()
        other.action_assign()
        foreign = other.move_line_ids[:1]
        foreign.qty_picked = 1
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create(
            {
                "wiz_barcode_id": screen.id,
                "line_ids": foreign.ids,
                "stock_move_ids": foreign.move_id.ids,
            }
        )
        with self.assertRaisesRegex(AccessError, "scan screen"):
            card.action_reset_lines()
        self.assertEqual(foreign.qty_picked, 1)

    def test_a_line_finished_by_a_manager_counts_as_scanned(self):
        """Une ligne déjà « terminée » par un responsable compte comme scannée :
        « terminée » de l'utilisateur du stock passe sur sa carte, sans
        nouvelle note."""
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scan_state = "done_forced"
        before = self.picking.message_ids
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create({"wiz_barcode_id": screen.id, "line_ids": self.line.ids})
        card.action_todo_next()
        self.assertEqual(self.line.barcode_scan_state, "done_forced")
        self.assertEqual(self.picking.message_ids, before)

    def _screen_and_cards(self, user):
        action = self.picking.with_user(user).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(user)
            .browse(action["res_id"])
        )
        return screen, self.env["wiz.stock.barcodes.read.todo"].with_user(user)

    def _done_card(self, user):
        """La carte « terminée » de l'écran sur la ligne du bon, prise
        complète : la carte ne réécrit pas la quantité de la ligne, ce qui
        recalculerait son état de scan."""
        self.line.qty_picked = self.line.quantity
        screen, cards = self._screen_and_cards(user)
        return cards.create({"wiz_barcode_id": screen.id, "line_ids": self.line.ids})

    def test_stock_user_must_scan_on_an_armed_exit(self):
        """Sur une sortie armée, « terminée » sans scan est refusée à un
        utilisateur du stock : il scanne (décision du lead du 04/11/2026)."""
        self.assertTrue(self.picking.picking_type_id._wms_scan_enforced())
        card = self._done_card(self.cariste)
        with self.assertRaisesRegex(UserError, "stock manager"):
            card.action_todo_next()
        self.assertNotEqual(self.line.barcode_scan_state, "done_forced")

    def test_stock_user_cannot_close_an_empty_card_on_an_armed_exit(self):
        """Une carte sans ligne (demande non réservée) ne se ferme pas non plus
        par l'utilisateur du stock sur une sortie armée."""
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create(
            {
                "wiz_barcode_id": screen.id,
                "stock_move_ids": self.line.move_id.ids,
                "product_id": self.line.product_id.id,
                "uom_id": self.line.product_id.uom_id.id,
                "product_uom_qty": self.line.quantity,
            }
        )
        self.assertFalse(card.line_ids)
        with self.assertRaisesRegex(UserError, "stock manager"):
            card.action_todo_next()
        self.assertEqual(self.picking.move_line_ids, self.line)

    def test_a_batch_screen_judges_each_transfer(self):
        """Sur l'écran d'un lot, chaque ligne est jugée sur son propre bon : le
        bon non armé garde « terminée » pour l'utilisateur du stock, le bon
        armé la lui refuse."""
        module = self.env["ir.module.module"]._get("stock_barcodes_picking_batch")
        if module.state != "installed":
            self.skipTest("stock_barcodes_picking_batch n'est pas installé")
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        unarmed = request.action_generate_picking()
        unarmed.action_assign()
        batch = self.env["stock.picking.batch"].create(
            {"picking_ids": [Command.set((self.picking | unarmed).ids)]}
        )
        unarmed.picking_type_id = self.picking.picking_type_id.warehouse_id.int_type_id
        self.assertFalse(unarmed.picking_type_id.wms_scan_required)
        action = batch.with_user(self.cariste).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.cariste)
            .browse(action["res_id"])
        )
        cards = self.env["wiz.stock.barcodes.read.todo"].with_user(self.cariste)
        free = unarmed.move_line_ids[:1]
        free.qty_picked = free.quantity
        cards.create({"wiz_barcode_id": screen.id, "line_ids": free.ids}).action_todo_next()
        self.assertEqual(free.barcode_scan_state, "done_forced")
        self.line.qty_picked = self.line.quantity
        card = cards.create({"wiz_barcode_id": screen.id, "line_ids": self.line.ids})
        with self.assertRaisesRegex(UserError, "stock manager"):
            card.action_todo_next()
        self.assertNotEqual(self.line.barcode_scan_state, "done_forced")

    def test_an_unlocked_batch_screen_takes_no_card_from_a_stock_user(self):
        """Lot déverrouillé : l'écran n'a ni bon ni lot, ses candidats sont tous
        les mouvements de l'article, quel que soit leur lot. Une carte y est
        refusée à l'utilisateur du stock, la ligne inchangée (relecture 33,
        décision du lead du 04/11/2026)."""
        module = self.env["ir.module.module"]._get("stock_barcodes_picking_batch")
        if module.state != "installed":
            self.skipTest("stock_barcodes_picking_batch n'est pas installé")
        batch = self.env["stock.picking.batch"].create(
            {"picking_ids": [Command.set(self.picking.ids)]}
        )
        action = batch.with_user(self.cariste).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.cariste)
            .browse(action["res_id"])
        )
        screen.candidate_picking_batch_ids.with_context(
            wiz_barcode_id=screen.id
        ).action_unlock_picking_batch()
        self.assertFalse(screen.picking_batch_id)
        self.line.qty_picked = self.line.quantity
        card = (
            self.env["wiz.stock.barcodes.read.todo"]
            .with_user(self.cariste)
            .create({"wiz_barcode_id": screen.id, "line_ids": self.line.ids})
        )
        with self.assertRaisesRegex(AccessError, "scan screen"):
            card.action_todo_next()
        self.assertNotEqual(self.line.barcode_scan_state, "done_forced")

    def test_a_card_mixing_two_transfers_is_refused(self):
        """Sur l'écran d'un lot, une carte qui porte les lignes du bon non armé
        et le mouvement du bon armé ne ferme pas ce mouvement par
        l'utilisateur du stock : en attente, « terminée » supprimerait sinon
        les réservations du bon armé sans scan (relecture 4, décision du lead
        du 04/11/2026)."""
        module = self.env["ir.module.module"]._get("stock_barcodes_picking_batch")
        if module.state != "installed":
            self.skipTest("stock_barcodes_picking_batch n'est pas installé")
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        unarmed = request.action_generate_picking()
        unarmed.action_assign()
        self.env["stock.picking.batch"].create(
            {"picking_ids": [Command.set((self.picking | unarmed).ids)]}
        )
        unarmed.picking_type_id = self.picking.picking_type_id.warehouse_id.int_type_id
        reserved = self.picking.move_line_ids
        action = self.picking.batch_id.with_user(self.cariste).action_barcode_scan()
        screen = (
            self.env["wiz.stock.barcodes.read.picking"]
            .with_user(self.cariste)
            .browse(action["res_id"])
        )
        free = unarmed.move_line_ids[:1]
        free.qty_picked = free.quantity
        card = (
            self.env["wiz.stock.barcodes.read.todo"]
            .with_user(self.cariste)
            .create(
                {
                    "wiz_barcode_id": screen.id,
                    "line_ids": free.ids,
                    "stock_move_ids": self.picking.move_ids.ids,
                }
            )
        )
        with self.assertRaisesRegex(UserError, "stock manager"):
            card.with_context(barcode_backorder_action="pending").action_todo_next()
        self.assertEqual(self.picking.move_line_ids, reserved)
        self.assertNotEqual(free.barcode_scan_state, "done_forced")

    def _second_move(self):
        """Un second mouvement réservé sur le bon armé, non fusionné au
        premier."""
        move = self.line.move_id.copy(
            {"picking_id": self.picking.id, "product_uom_qty": 5}
        )
        move._action_confirm(merge=False)
        move._action_assign()
        self.assertTrue(move.move_line_ids)
        return move

    def test_a_scanned_line_cannot_carry_another_move_away(self):
        """Une carte qui porte une ligne scannée du mouvement A et le mouvement
        B, non scanné, du même bon armé : « terminée » en attente supprimerait
        les réservations de B ; l'utilisateur du stock est refusé, comme pour
        B lui-même (relecture 6, décision du lead du 04/11/2026)."""
        other = self._second_move()
        reserved = other.move_line_ids
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scanned = True
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create(
            {
                "wiz_barcode_id": screen.id,
                "line_ids": self.line.ids,
                "stock_move_ids": other.ids,
            }
        )
        with self.assertRaisesRegex(UserError, "stock manager"):
            card.with_context(barcode_backorder_action="pending").action_todo_next()
        self.assertEqual(other.move_line_ids, reserved)

    def test_the_cards_the_screen_builds_still_close(self):
        """Les trois cartes que l'écran monte (OCA ``_prepare_fill_record_values``)
        se ferment comme avant : par ligne scannée, par mouvement dont toutes
        les lignes sont scannées, et mouvement sans réservation clos par le
        responsable, avec la trace."""
        other = self._second_move()
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scanned = True
        screen, cards = self._screen_and_cards(self.cariste)
        pending = {"barcode_backorder_action": "pending"}
        cards.create(
            {
                "wiz_barcode_id": screen.id,
                "line_ids": self.line.ids,
                "stock_move_ids": self.line.move_id.ids,
                "is_stock_move_line_origin": True,
            }
        ).with_context(**pending).action_todo_next()
        self.assertEqual(self.line.barcode_scan_state, "done_forced")
        other.move_line_ids.qty_picked = 1
        other.move_line_ids.sudo().barcode_scanned = True
        cards.create(
            {
                "wiz_barcode_id": screen.id,
                "line_ids": other.move_line_ids.ids,
                "stock_move_ids": other.ids,
            }
        ).with_context(**pending).action_todo_next()
        self.assertEqual(other.barcode_backorder_action, "pending")
        other.move_line_ids.unlink()
        before = self.picking.message_ids
        screen, cards = self._screen_and_cards(self.manager)
        cards.create(
            {
                "wiz_barcode_id": screen.id,
                "stock_move_ids": other.ids,
                "is_extra_line": True,
            }
        ).action_todo_next()
        self.assertEqual(other.barcode_backorder_action, "create_backorder")
        self.assertEqual(len(self.picking.message_ids - before), 1)

    def test_a_card_cannot_finish_its_unscanned_line_through_another_move(self):
        """Une carte qui porte une ligne non scannée du bon armé et un autre
        mouvement dont les lignes sont scannées : « terminée » en attente
        marquerait la ligne « done_forced » ; l'utilisateur du stock est
        refusé (relecture 7, décision du lead du 04/11/2026)."""
        other = self._second_move()
        other.move_line_ids.qty_picked = 1
        other.move_line_ids.sudo().barcode_scanned = True
        self.line.qty_picked = self.line.quantity
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create(
            {
                "wiz_barcode_id": screen.id,
                "line_ids": self.line.ids,
                "stock_move_ids": other.ids,
            }
        )
        with self.assertRaisesRegex(UserError, "stock manager"):
            card.with_context(barcode_backorder_action="pending").action_todo_next()
        self.assertNotEqual(self.line.barcode_scan_state, "done_forced")

    def test_the_screen_cannot_finish_an_unscanned_line_for_a_stock_user(self):
        """« Forcer » finit les lignes de l'écran par l'écriture de
        « done_forced » sous la permission de l'écran (``stock_barcodes``
        ``action_done``), après le choix du bon, même quand l'écran n'en avait
        pas : la règle tient sur cette écriture, au responsable seul, avec la
        note (relecture 7, décision du lead du 04/11/2026)."""
        self.line.qty_picked = self.line.quantity
        line = with_scan_mark_guard(self.line.with_user(self.cariste))
        with self.assertRaisesRegex(UserError, "stock manager"):
            line.write({"barcode_scan_state": "done_forced"})
        self.assertNotEqual(self.line.barcode_scan_state, "done_forced")
        before = self.picking.message_ids
        with_scan_mark_guard(self.line.with_user(self.manager)).write(
            {"barcode_scan_state": "done_forced"}
        )
        self.assertEqual(self.line.barcode_scan_state, "done_forced")
        self.assertEqual(len(self.picking.message_ids - before), 1)

    def test_closing_a_demand_without_scan_is_for_the_manager(self):
        """Clore la demande d'un mouvement armé dont aucune ligne n'est
        scannée (carte vide : reliquat ou abandon, champ d'OCA) revient au
        responsable, noté au bon, même par une écriture directe ; la remise
        « en attente » reste libre (décision du lead du 04/11/2026)."""
        moves = self.picking.move_ids
        for action in ("create_backorder", "skip_backorder"):
            with self.assertRaisesRegex(UserError, "stock manager"):
                moves.with_user(self.cariste).write({"barcode_backorder_action": action})
        self.assertEqual(moves.barcode_backorder_action, "pending")
        moves.with_user(self.cariste).write({"barcode_backorder_action": "pending"})
        before = self.picking.message_ids
        moves.with_user(self.manager).write({"barcode_backorder_action": "skip_backorder"})
        self.assertEqual(moves.barcode_backorder_action, "skip_backorder")
        self.assertEqual(len(self.picking.message_ids - before), 1)
        # La même décision, réécrite, ne clôt rien de plus : pas de nouvelle
        # note (relecture 9).
        moves.with_user(self.manager).write({"barcode_backorder_action": "skip_backorder"})
        self.assertEqual(len(self.picking.message_ids - before), 1)

    def _partial_line(self):
        """La ligne réserve toute la demande ; 1 seule unité est prélevée."""
        move = self.line.move_id
        self.assertEqual(move.move_line_ids, self.line)
        self.assertGreater(self.line.quantity, 1)
        self.line.qty_picked = 1
        return move

    # L'abandon de la demande non couverte se juge à la validation, là où il
    # a lieu (``stock_barcodes`` ``stock.move._action_done``, ou « Pas de
    # reliquat » d'Odoo) : décision du lead du 04/11/2026, relecture 11.

    def test_a_partial_scan_does_not_cover_the_demand(self):
        """Un scan partiel (1 sur la réservation) ne couvre que ce qu'il a
        prélevé : abandonner le reste à la validation revient au responsable,
        noté au bon avec l'écart (relectures 8 et 10)."""
        move = self._partial_line()
        self.line.sudo().barcode_scanned = True
        move.with_user(self.cariste).write({"barcode_backorder_action": "skip_backorder"})
        with self.assertRaisesRegex(UserError, "stock manager"):
            move.with_user(self.cariste)._action_done()
        self.env.invalidate_all()
        self.assertNotEqual(move.state, "done")
        before = self.picking.message_ids
        gap = move.product_qty - 1
        move.with_user(self.manager)._action_done()
        self.assertEqual(move.state, "done")
        self.assertIn(
            f"lot -, pallet -, {gap} {move.product_id.uom_id.name}.",
            str((self.picking.message_ids - before).body),
        )

    def test_odoo_no_backorder_is_judged_too(self):
        """« Pas de reliquat » d'Odoo abandonne le reste de même : refusé à
        l'utilisateur du stock sur une sortie armée."""
        move = self._partial_line()
        self.line.sudo().barcode_scanned = True
        with self.assertRaisesRegex(UserError, "stock manager"):
            move.with_user(self.cariste)._action_done(cancel_backorder=True)
        self.env.invalidate_all()
        self.assertNotEqual(move.state, "done")

    def test_a_backorder_is_not_an_abandonment(self):
        """Avec un reliquat, rien n'est abandonné : la validation partielle
        reste à l'utilisateur du stock."""
        move = self._partial_line()
        self.line.sudo().barcode_scanned = True
        move.with_user(self.cariste).write({"barcode_backorder_action": "create_backorder"})
        move.with_user(self.cariste)._action_done()
        self.assertEqual(move.state, "done")

    def test_raising_the_demand_after_the_scan_is_judged_at_validation(self):
        """La demande relevée après un scan complet n'est plus couverte :
        l'abandonner à la validation revient au responsable, quelle que soit
        l'écriture qui l'a relevée (relectures 9 et 11)."""
        move = self.line.move_id
        self.assertEqual(move.move_line_ids, self.line)
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scanned = True
        move.with_user(self.cariste).write({"barcode_backorder_action": "skip_backorder"})
        move.with_user(self.cariste).write({"product_uom_qty": move.product_uom_qty * 2})
        with self.assertRaisesRegex(UserError, "stock manager"):
            move.with_user(self.cariste)._action_done()
        self.env.invalidate_all()
        self.assertNotEqual(move.state, "done")

    def test_a_partly_finished_line_covers_what_was_picked(self):
        """« terminée » finit une ligne avec ce qui a été prélevé
        (``stock_barcodes`` ``action_todo_next``) : une ligne « done_forced »
        couvre son prélevé, pas sa réservation."""
        move = self._partial_line()
        self.line.sudo().barcode_scan_state = "done_forced"
        move.with_user(self.cariste).write({"barcode_backorder_action": "skip_backorder"})
        with self.assertRaisesRegex(UserError, "stock manager"):
            move.with_user(self.cariste)._action_done()
        self.line.qty_picked = self.line.quantity
        move.with_user(self.cariste)._action_done()
        self.assertEqual(move.state, "done")

    def test_a_picked_unreserved_line_is_not_deleted_by_a_stock_user(self):
        """Une ligne prélevée sans réservation (quantité réservée nulle), non
        scannée, que la carte « terminée » en attente supprimerait, suit la
        règle des lignes réservées (relecture 11, décision du lead du
        04/11/2026)."""
        # Prélevée en partie, puis réservation retirée : le prélevé reste
        # (``stock_move_line_qty_picked`` ``write``).
        self.line.qty_picked = 1
        self.line.quantity = 0
        self.assertEqual(self.line.qty_picked, 1)
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create(
            {"wiz_barcode_id": screen.id, "stock_move_ids": self.line.move_id.ids}
        )
        with self.assertRaisesRegex(UserError, "stock manager"):
            card.with_context(barcode_backorder_action="pending").action_todo_next()
        self.env.invalidate_all()
        self.assertTrue(self.line.exists())

    def _line_vals(self, quantity=1):
        return {
            "move_id": self.line.move_id.id,
            "picking_id": self.picking.id,
            "product_id": self.line.product_id.id,
            "uom_id": self.line.uom_id.id,
            "location_id": self.line.location_id.id,
            "location_dest_id": self.line.location_dest_id.id,
            "quantity": quantity,
        }

    def test_a_personal_default_does_not_mark_a_created_line(self):
        """Une valeur par défaut personnelle (``ir.default``) « scannée » ne
        marque pas une ligne créée hors de l'écran : la création est jugée sur
        la ligne créée, refusée, rien ne reste (relecture 21, décision du lead
        du 04/11/2026). Posée en sudo : un utilisateur ne la pose plus
        (relecture 25)."""
        self.env["ir.default"].set(
            "stock.move.line", "barcode_scanned", True, user_id=self.cariste.id
        )
        before = self.line.move_id.move_line_ids
        with self.assertRaises(AccessError):
            self.env["stock.move.line"].with_user(self.cariste).create(self._line_vals())
        self.env.invalidate_all()
        self.assertEqual(self.line.move_id.move_line_ids, before)

    def test_a_scan_mark_never_has_a_personal_default(self):
        """Une valeur par défaut personnelle sur la marque, « scannée » ou
        « terminée », est refusée à l'utilisateur, à la création comme à
        l'écriture (relecture 25, décision du lead du 04/11/2026)."""
        defaults = self.env["ir.default"].with_user(self.cariste)
        for field_name, value in (
            ("barcode_scanned", True),
            ("barcode_scan_state", "done_forced"),
        ):
            with self.assertRaises(AccessError):
                defaults.set(
                    "stock.move.line", field_name, value, user_id=self.cariste.id
                )
        # Une valeur par défaut permise, passée ensuite sur la marque.
        defaults.set("stock.move.line", "lot_name", "x", user_id=self.cariste.id)
        own = defaults.search([("user_id", "=", self.cariste.id)])
        self.assertTrue(own)
        mark = self.env["ir.model.fields"]._get("stock.move.line", "barcode_scanned")
        with self.assertRaises(AccessError):
            own.write({"field_id": mark.id, "json_value": "true"})

    def test_a_caught_default_refusal_leaves_no_default(self):
        """Un appelant serveur qui attrape le refus ne garde pas la valeur par
        défaut : rien n'est enregistré (relecture 26, décision du lead du
        04/11/2026). Attrapé sans ``assertRaises``, qui a son propre point de
        sauvegarde."""
        refused = False
        try:
            self.env["ir.default"].with_user(self.cariste).set(
                "stock.move.line", "barcode_scanned", True, user_id=self.cariste.id
            )
        except AccessError:
            refused = True
        self.assertTrue(refused)
        mark = self.env["ir.model.fields"]._get("stock.move.line", "barcode_scanned")
        self.assertFalse(
            self.env["ir.default"].search([("field_id", "=", mark.id)])
        )

    def test_an_empty_card_after_a_refused_default_creates_an_unmarked_line(self):
        """Le défaut personnel refusé, la carte sans réservation, en attente,
        réserve à nouveau sous la permission de l'écran : la ligne créée n'est
        pas marquée (relecture 25)."""
        with self.assertRaises(AccessError):
            self.env["ir.default"].with_user(self.cariste).set(
                "stock.move.line", "barcode_scanned", True, user_id=self.cariste.id
            )
        move = self.line.move_id
        move._do_unreserve()
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create({"wiz_barcode_id": screen.id, "stock_move_ids": move.ids})
        card.with_context(barcode_backorder_action="pending").action_todo_next()
        self.assertTrue(move.move_line_ids)
        self.assertFalse(move.move_line_ids.filtered("barcode_scanned"))

    def _scanned_line(self):
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scanned = True
        self.assertTrue(self.line.barcode_scanned)
        return self.line, self.env["stock.package"].create({"name": "Q-438"})

    def test_a_pallet_changed_after_its_scan_loses_the_mark(self):
        """Le cariste scanne P, puis écrit la palette Q sur la ligne : la marque
        ne vaut que pour ce qui a été scanné, elle tombe, et la validation
        refuse la ligne non scannée (relecture 21, décision du lead du
        04/11/2026)."""
        line, other = self._scanned_line()
        line.with_user(self.cariste).write({"package_id": other.id})
        self.assertFalse(line.barcode_scanned)
        self.assertNotEqual(line.barcode_scan_state, "done_forced")
        with self.assertRaisesRegex(UserError, "n'ont pas été scannées"):
            self.picking.with_user(self.cariste).button_validate()
        self.assertNotEqual(self.picking.state, "done")

    def test_a_lot_name_changed_after_the_scan_loses_the_mark(self):
        """Le nom de lot devient le lot à la validation d'un type qui crée ses
        lots : écrit hors de l'écran sur la ligne scannée, la marque tombe
        (relecture 36, décision du lead du 04/11/2026)."""
        line, _other = self._scanned_line()
        line.with_user(self.cariste).write({"lot_name": "LOT-438-B"})
        self.assertFalse(line.barcode_scanned)

    def test_a_move_product_changed_after_the_scan_loses_the_mark(self):
        """Le cariste écrit un autre article sur le mouvement de la ligne
        scannée : la ligne n'est plus sur un mouvement de son article, la
        marque tombe et la validation refuse (relecture 39, décision du lead
        du 04/11/2026)."""
        line, _other = self._scanned_line()
        # Copie de l'article de la ligne : elle garde la catégorie sanitaire
        # que `wms_onssa_ma` exige en installation combinée.
        product = line.product_id.copy({"name": "Autre article 438"})
        line.move_id.with_user(self.cariste).write({"product_id": product.id})
        self.assertFalse(line.barcode_scanned)
        with self.assertRaises(UserError):
            self.picking.with_user(self.cariste).button_validate()
        self.assertNotEqual(self.picking.state, "done")

    def test_a_quant_changed_after_the_scan_loses_the_mark(self):
        """Le cariste écrit sur la ligne scannée le quant d'une autre palette :
        le cœur y recopie la palette et le lot du quant (``_copy_quant_info``),
        la marque tombe (relecture 28, décision du lead du 04/11/2026)."""
        line, other = self._scanned_line()
        quants = self.env["stock.quant"].sudo()
        quants._update_available_quantity(
            line.product_id, line.location_id, line.quantity,
            lot_id=line.lot_id, package_id=other, owner_id=line.owner_id,
        )
        quant = quants._gather(
            line.product_id, line.location_id, lot_id=line.lot_id,
            package_id=other, owner_id=line.owner_id, strict=True,
        )
        line.with_user(self.cariste).write({"quant_id": quant.id})
        self.assertEqual(line.package_id, other)
        self.assertFalse(line.barcode_scanned)

    def test_a_picked_quantity_raised_after_the_scan_loses_the_mark(self):
        """Une palette entamée scannée ne compte que par « + N » (décision de
        Rachid du 02/11/2026) : la quantité prélevée montée par le serveur, la
        marque tombe (relecture 23, décision du lead du 04/11/2026). « + N »,
        lui, la garde : test_plus_n_counts_only_the_scanned_pallet."""
        self.line.qty_picked = 1
        self.line.sudo().barcode_scanned = True
        self.line.with_user(self.cariste).write({"qty_picked": self.line.quantity})
        self.assertFalse(self.line.barcode_scanned)

    def test_picked_toggled_after_the_scan_loses_the_mark(self):
        """« prélevée » décochée puis recochée : OCA remet la quantité
        prélevée à zéro, puis à la quantité réservée ; la quantité attestée
        monterait sans scan, la marque tombe (relecture 27, décision du lead
        du 04/11/2026)."""
        self.line.qty_picked = 1
        self.line.sudo().barcode_scanned = True
        self.assertLess(self.line.qty_picked, self.line.quantity)
        cariste_line = self.line.with_user(self.cariste)
        cariste_line.write({"picked": False})
        cariste_line.write({"picked": True})
        self.assertEqual(self.line.qty_picked, self.line.quantity)
        self.assertFalse(self.line.barcode_scanned)

    def test_a_unit_changed_after_the_scan_loses_the_mark(self):
        """Une ligne scannée pour 1 unité, son unité passée à la douzaine :
        la quantité qu'elle atteste changerait, la marque tombe (relecture
        24, décision du lead du 04/11/2026)."""
        self.line.qty_picked = 1
        self.line.sudo().barcode_scanned = True
        dozen = self.env.ref("uom.product_uom_dozen")
        self.line.with_user(self.cariste).write({"uom_id": dozen.id})
        self.assertFalse(self.line.barcode_scanned)

    def test_the_screen_rescan_keeps_its_mark(self):
        """La palette écrite par l'écran, sous sa permission, garde la
        marque qu'il pose."""
        line, other = self._scanned_line()
        with_scan_mark_guard(line.with_user(self.cariste)).write(
            {"package_id": other.id}
        )
        self.assertTrue(line.barcode_scanned)

    def test_a_forged_scan_default_does_not_mark_reassigned_lines(self):
        """« terminée » d'une carte sans réservation, en attente, réserve à
        nouveau sous la permission de l'écran : une valeur par défaut du
        contexte RPC n'y marque pas les lignes créées scannées (relecture 19,
        décision du lead du 04/11/2026)."""
        move = self.line.move_id
        move._do_unreserve()
        self.assertFalse(move.move_line_ids)
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create({"wiz_barcode_id": screen.id, "stock_move_ids": move.ids})
        card.with_context(
            barcode_backorder_action="pending",
            default_barcode_scanned=True,
            default_barcode_scan_state="done_forced",
        ).action_todo_next()
        self.assertTrue(move.move_line_ids)
        self.assertFalse(move.move_line_ids.filtered("barcode_scanned"))
        self.assertNotIn("done_forced", move.move_line_ids.mapped("barcode_scan_state"))

    def test_a_caught_card_refusal_leaves_the_card_open(self):
        """Un appelant serveur qui attrape le refus de « terminée » ne garde
        pas la carte terminée : ``assertRaises`` ouvre son propre point de
        sauvegarde, d'où un ``try`` nu (relecture 11)."""
        self.line.qty_picked = self.line.quantity
        screen, cards = self._screen_and_cards(self.cariste)
        card = cards.create(
            {
                "wiz_barcode_id": screen.id,
                "line_ids": self.line.ids,
                "product_id": self.line.product_id.id,
                "uom_id": self.line.product_id.uom_id.id,
                "product_uom_qty": self.line.quantity,
            }
        )
        refused = False
        try:
            card.action_todo_next()
        except UserError as error:
            refused = "stock manager" in str(error)
        self.assertTrue(refused, "« terminée » passed for a stock user on an armed exit")
        self.env.invalidate_all()
        self.assertNotEqual(card.state, "done_forced")
        self.assertNotEqual(self.line.barcode_scan_state, "done_forced")

    def test_stock_user_still_unreserves_natively(self):
        """Hors de l'écran, annuler la réservation reste à l'utilisateur du
        stock : Odoo supprime les lignes réservées, sans refus."""
        self.picking.with_user(self.cariste).do_unreserve()
        self.assertFalse(self.picking.move_line_ids)

    def test_stock_manager_forces_an_armed_exit_line_with_a_trace(self):
        """Le responsable du stock garde « terminée » : validation forcée,
        notée au bon (qui, quelle ligne)."""
        before = self.picking.message_ids
        card = self._done_card(self.manager)
        lot = self.line.lot_id.name or "-"
        qty = self.line.qty_picked
        card.action_todo_next()
        self.assertEqual(self.line.barcode_scan_state, "done_forced")
        trace = self.picking.message_ids - before
        self.assertEqual(len(trace), 1)
        self.assertIn("Stock manager", trace.body)
        self.assertIn(self.line.product_id.display_name, trace.body)
        self.assertIn(f"lot {lot}", trace.body)
        self.assertIn(f"{qty} {self.line.uom_id.name}", trace.body)

    def test_unarmed_exit_keeps_the_done_card(self):
        """Sans scan exigé, « terminée » reste à l'utilisateur du stock, sans
        trace."""
        self.picking.picking_type_id.wms_scan_required = False
        before = self.picking.message_ids
        self._done_card(self.cariste).action_todo_next()
        self.assertEqual(self.line.barcode_scan_state, "done_forced")
        self.assertEqual(self.picking.message_ids, before)

    # Une marque ne vaut que sur le bon où elle a été posée sous la règle
    # armée (``wms_mark_picking_id``) : à la validation, une ligne déplacée
    # hors de l'écran, ou marquée sur un bon non armé, reste à scanner ; les
    # découpes d'Odoo (reliquat, fusion) la laissent valoir sur son bon ou
    # sur son reliquat (tâche 462, qui remplace les gardes de déplacement
    # des relectures 12 à 40).

    def _pending(self, picking):
        """Les lignes que la validation de ``picking`` refuserait."""
        return picking._wms_leaving_lines().filtered(
            lambda line: line._wms_scan_pending(picking)
        )

    def _scan_on_screen(self, line):
        line.qty_picked = line.quantity
        with_scan_mark_guard(line.with_user(self.cariste)).barcode_scanned = True

    def _assert_refused_at_validation(self, picking, line):
        self.assertIn(line, self._pending(picking))
        with self.assertRaisesRegex(UserError, "n'ont pas été scannées"):
            picking.with_user(self.cariste)._wms_check_scan_points()

    def _marked_unarmed_line(self, mark=True):
        request = self._make_request()
        self._import(
            request,
            [list(HEADER), ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""]],
        )
        unarmed = request.action_generate_picking()
        unarmed.action_assign()
        unarmed.picking_type_id = self.picking.picking_type_id.warehouse_id.int_type_id
        self.assertFalse(unarmed.picking_type_id.wms_scan_required)
        line = unarmed.move_line_ids[:1]
        if mark:
            line.qty_picked = line.quantity
            line.sudo().barcode_scan_state = "done_forced"
        return line

    def test_the_screen_scan_records_its_transfer(self):
        """Le scan à l'écran d'une sortie armée pose le bon de la marque : la
        ligne passe à la validation ; la marque retirée, le bon de la marque
        l'est aussi (tâche 462)."""
        self._scan_on_screen(self.line)
        self.assertEqual(self.line.wms_mark_picking_id, self.picking)
        self.assertNotIn(self.line, self._pending(self.picking))
        self.line.with_user(self.cariste).write({"barcode_scanned": False})
        self.assertFalse(self.line.wms_mark_picking_id)

    def test_a_manager_done_on_an_armed_exit_records_its_transfer(self):
        """« terminée » d'un responsable sur la sortie armée pose le bon de la
        marque : la ligne passe à la validation (tâche 462)."""
        self._done_card(self.manager).action_todo_next()
        self.assertEqual(self.line.barcode_scan_state, "done_forced")
        self.assertEqual(self.line.wms_mark_picking_id, self.picking)
        self.assertNotIn(self.line, self._pending(self.picking))

    def test_the_mark_transfer_is_written_by_the_scan_only(self):
        """Le bon de la marque, écrit ou posé à la création hors de l'écran et
        hors sudo : refusé, rien n'est écrit (tâche 462)."""
        with self.assertRaises(AccessError):
            self.line.with_user(self.cariste).write(
                {"wms_mark_picking_id": self.picking.id}
            )
        self.env.invalidate_all()
        self.assertFalse(self.line.wms_mark_picking_id)
        before = self.line.move_id.move_line_ids
        with self.assertRaises(AccessError):
            self.env["stock.move.line"].with_user(self.cariste).create(
                {
                    "move_id": self.line.move_id.id,
                    "picking_id": self.picking.id,
                    "product_id": self.line.product_id.id,
                    "uom_id": self.line.uom_id.id,
                    "location_id": self.line.location_id.id,
                    "location_dest_id": self.line.location_dest_id.id,
                    "quantity": 1,
                    "wms_mark_picking_id": self.picking.id,
                }
            )
        self.env.invalidate_all()
        self.assertEqual(self.line.move_id.move_line_ids, before)

    def test_a_mark_taken_unarmed_does_not_count_once_armed(self):
        """Une ligne « terminée » ou « scannée » sur un bon non armé, puis le
        bon passé par le cariste sur le type de la sortie armée : l'armement
        n'est plus refusé, la ligne reste à scanner à la validation
        (relectures 18 et 29, tâche 462)."""
        armed_type = self.picking.picking_type_id
        for forced in (True, False):
            with self.subTest(forced=forced):
                line = self._marked_unarmed_line(mark=forced)
                if not forced:
                    line.qty_picked = line.quantity
                    line.sudo().barcode_scanned = True
                self.assertFalse(line.wms_mark_picking_id)
                picking = line.picking_id
                picking.with_user(self.cariste).picking_type_id = armed_type
                self.assertEqual(picking.picking_type_id, armed_type)
                self._assert_refused_at_validation(picking, line)

    def _done_while_unarmed(self):
        """La ligne de la sortie « terminée » pendant que son type n'est pas
        armé, puis le type armé à nouveau : la marque n'y vaut pas."""
        picking_type = self.picking.picking_type_id
        picking_type.sudo().wms_scan_required = False
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scan_state = "done_forced"
        picking_type.sudo().wms_scan_required = True
        self.assertFalse(self.line.wms_mark_picking_id)

    def test_done_over_a_mark_taken_unarmed_follows_the_manager_rule(self):
        """« terminée » sur une ligne dont la marque ne vaut pas sur la sortie
        armée : refusée au cariste, rien ne change ; le responsable la finit,
        notée au bon, et la marque vaut alors (relecture codex de la tâche
        462)."""
        self._done_while_unarmed()
        with self.assertRaisesRegex(UserError, "stock manager"):
            self._done_card(self.cariste).action_todo_next()
        self.assertFalse(self.line.wms_mark_picking_id)
        self.assertIn(self.line, self._pending(self.picking))
        notes = len(self.picking.message_ids)
        self._done_card(self.manager).action_todo_next()
        self.assertEqual(self.line.wms_mark_picking_id, self.picking)
        self.assertNotIn(self.line, self._pending(self.picking))
        self.assertGreater(len(self.picking.message_ids), notes)

    def test_a_mark_changed_while_unarmed_does_not_count_once_rearmed(self):
        """Ligne scannée sur la sortie armée ; le type désarmé, le cariste
        monte la quantité prélevée : la marque reste, mais perd son bon ; le
        type armé à nouveau, la ligne est à scanner (relecture codex de la
        tâche 462)."""
        self._scan_on_screen(self.line)
        picking_type = self.picking.picking_type_id
        picking_type.sudo().wms_scan_required = False
        self.line.with_user(self.cariste).qty_picked = self.line.quantity + 1
        self.assertTrue(self.line.barcode_scanned)
        self.assertFalse(self.line.wms_mark_picking_id)
        picking_type.sudo().wms_scan_required = True
        self._assert_refused_at_validation(self.picking, self.line)

    def test_the_daily_report_names_an_exit_finished_unarmed(self):
        """Le relevé quotidien nomme la sortie en retard dont la seule ligne
        est « terminée » hors de la règle armée (relecture codex de la tâche
        462)."""
        self._done_while_unarmed()
        self.picking.sudo().scheduled_date = fields.Datetime.subtract(
            fields.Datetime.now(), days=1
        )
        self.assertIn(self.picking, self.env["stock.picking"]._wms_unscanned_pickings())

    def test_arming_a_type_leaves_marks_taken_before_pending(self):
        """Type non armé : une ligne « terminée » sur sa sortie. Le responsable
        arme le type, puis la société redevient 3PL : rien n'est refusé, la
        ligne reste à scanner à la validation (relectures 34 à 38, tâche
        462)."""
        picking_type = self.picking.picking_type_id
        picking_type.sudo().wms_scan_required = False
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scan_state = "done_forced"
        self.assertFalse(self.line.wms_mark_picking_id)
        picking_type.with_user(self.manager).wms_scan_required = True
        self._assert_refused_at_validation(self.picking, self.line)
        company = self.picking.company_id
        company.sudo().wms_3pl = False
        company.sudo().wms_3pl = True
        self.assertTrue(picking_type._wms_scan_enforced())
        self._assert_refused_at_validation(self.picking, self.line)

    def test_a_marked_line_moved_onto_an_armed_exit_loses_its_mark(self):
        """Une ligne « terminée » sur un bon non armé, rattachée par le
        cariste au mouvement d'une sortie armée : elle y arrive sans marque
        (relecture 22, décision du lead du 04/11/2026)."""
        line = self._marked_unarmed_line()
        line.with_user(self.cariste).write(
            {"move_id": self.line.move_id.id, "picking_id": self.picking.id}
        )
        self.assertEqual(line.picking_id, self.picking)
        self.assertNotEqual(line.barcode_scan_state, "done_forced")

    def test_a_marked_line_put_on_an_armed_exit_alone_loses_its_mark(self):
        """Le bon seul, son mouvement resté sur le bon non armé : la carte de
        la sortie armée la verrait « terminée » ; elle y arrive sans marque
        (relecture 22, point 1)."""
        line = self._marked_unarmed_line()
        line.with_user(self.cariste).write({"picking_id": self.picking.id})
        self.assertEqual(line.picking_id, self.picking)
        self.assertNotEqual(line.barcode_scan_state, "done_forced")

    def test_a_scan_carried_through_an_unarmed_transfer_is_lost(self):
        """Une ligne scannée sur la sortie armée, passée par le cariste sur le
        mouvement d'un bon non armé, puis ce bon armé : la
        marque prise sur la sortie ne vaut pas sur l'autre bon (relecture 22,
        point 2)."""
        self.line.qty_picked = self.line.quantity
        self.line.sudo().barcode_scanned = True
        other = self._marked_unarmed_line(mark=False)
        self.line.with_user(self.cariste).write(
            {"move_id": other.move_id.id, "picking_id": other.picking_id.id}
        )
        self.assertFalse(self.line.barcode_scanned)
        other.picking_id.with_user(self.cariste).picking_type_id = (
            self.picking.picking_type_id
        )
        self.assertFalse(self.line.barcode_scanned)

    def test_a_scanned_move_leaving_its_exit_is_pending_elsewhere(self):
        """Le mouvement scanné de la sortie armée, passé par le cariste sur un
        bon non armé, puis ce bon armé : la marque, prise sur la sortie, ne
        vaut pas sur l'autre bon (relecture 22, tâche 462)."""
        self._scan_on_screen(self.line)
        other = self._marked_unarmed_line(mark=False).picking_id
        self.line.move_id.with_user(self.cariste).write({"picking_id": other.id})
        other.with_user(self.cariste).picking_type_id = self.picking.picking_type_id
        self._assert_refused_at_validation(other, self.line)

    def test_odoo_merge_in_the_same_transfer_keeps_the_mark(self):
        """La fusion d'Odoo rattache la ligne scannée au mouvement du même
        article sur le même bon : la marque reste (relecture 22)."""
        other = self._second_move()
        line = other.move_line_ids[:1]
        line.qty_picked = line.quantity
        line.sudo().barcode_scanned = True
        other.with_user(self.cariste)._merge_moves(merge_into=self.line.move_id)
        self.assertEqual(line.move_id, self.line.move_id)
        self.assertTrue(line.barcode_scanned)

    def test_a_scanned_line_left_by_its_move_does_not_hide_the_others(self):
        """Sortie armée à deux mouvements : la ligne scannée de l'un reste sur
        la sortie quand le cariste passe son mouvement sur un autre bon.
        Aucun mouvement de la sortie n'est alors prélevé, Odoo les prélèverait
        tous : la validation refuse la ligne non scannée de l'autre
        (relecture codex de la tâche 462)."""
        product = self._make_product("Article F 462", "PF-462")
        self._make_pallet(product, 50, owner=self.alpha, name="F462")
        request = self._make_request()
        self._import(
            request,
            [
                list(HEADER),
                ["REF-A", "PA-082", "Article A", 10, "carton", "", "", ""],
                ["REF-F", "PF-462", "Article F", 10, "carton", "", "", ""],
            ],
        )
        picking = request.action_generate_picking()
        picking.action_assign()
        self.assertEqual(len(picking.move_ids), 2)
        scanned, other = picking.move_ids[0], picking.move_ids[1]
        self._scan_on_screen(scanned.move_line_ids[:1])
        elsewhere = self._marked_unarmed_line(mark=False).picking_id
        scanned.with_user(self.cariste).write({"picking_id": elsewhere.id})
        self.assertFalse(any(picking.move_ids.mapped("picked")))
        self._assert_refused_at_validation(picking, other.move_line_ids[:1])

    def test_a_move_with_marked_lines_moved_onto_an_armed_exit_is_pending(self):
        """Le mouvement de la ligne « terminée » d'un bon non armé, passé par
        le cariste sur la sortie armée : rien n'est refusé, la ligne reste à
        scanner à la validation de la sortie (tâche 462)."""
        line = self._marked_unarmed_line()
        line.move_id.with_user(self.cariste).write({"picking_id": self.picking.id})
        self._assert_refused_at_validation(self.picking, line)

    def test_a_scanned_line_moved_off_its_exit_is_pending(self):
        """Une ligne scannée de la sortie armée, passée seule par le cariste
        sur un autre bon : rien n'est refusé, la validation de la sortie la
        refuse (relecture 15, tâche 462)."""
        self._scan_on_screen(self.line)
        other = self._marked_unarmed_line().picking_id
        self.line.with_user(self.cariste).write({"picking_id": other.id})
        self._assert_refused_at_validation(self.picking, self.line)

    def test_a_line_created_off_its_move_transfer_is_pending(self):
        """Le cariste crée une ligne du mouvement de la sortie armée posée sur
        un bon non armé, où une carte la termine sans responsable : rien n'est
        refusé, la marque prise là ne vaut pas à la validation de la sortie
        (relecture 17, tâche 462)."""
        other = self._marked_unarmed_line(mark=False).picking_id
        line = self.env["stock.move.line"].with_user(self.cariste).create(
            {
                "move_id": self.line.move_id.id,
                "picking_id": other.id,
                "product_id": self.line.product_id.id,
                "uom_id": self.line.uom_id.id,
                "location_id": self.line.location_id.id,
                "location_dest_id": self.line.location_dest_id.id,
                "quantity": 1,
            }
        )
        line.qty_picked = 1
        line.sudo().barcode_scan_state = "done_forced"
        self.assertFalse(line.wms_mark_picking_id)
        self._assert_refused_at_validation(self.picking, line)

    def test_a_move_moved_onto_an_armed_exit_leaves_its_lines_pending(self):
        """Un mouvement passé par le cariste d'un bon non armé sur la sortie
        armée laisse ses lignes sur l'ancien bon, où une carte les termine
        sans responsable : la validation de la sortie les refuse (relecture
        16, tâche 462)."""
        line = self._marked_unarmed_line(mark=False)
        line.move_id.with_user(self.cariste).write({"picking_id": self.picking.id})
        line.qty_picked = line.quantity
        line.sudo().barcode_scan_state = "done_forced"
        self.assertNotEqual(line.picking_id, self.picking)
        self._assert_refused_at_validation(self.picking, line)

    def test_a_forged_backorder_link_does_not_carry_a_mark(self):
        """Le cariste veut poser sur la sortie armée un lien de reliquat vers un
        bon non armé, pour y faire valoir les lignes marquées : le lien ne se
        pose pas à la main (``wms_outbound_request``), et le mouvement passé
        sur la sortie y reste à scanner (relecture 15, tâche 462)."""
        line = self._marked_unarmed_line()
        home = line.move_id.picking_id
        with self.assertRaisesRegex(UserError, "never by hand"):
            self.picking.with_user(self.cariste).backorder_id = home
        line.move_id.with_user(self.cariste).write({"picking_id": self.picking.id})
        self._assert_refused_at_validation(self.picking, line)

    def test_arming_a_transfer_whose_line_sits_elsewhere_leaves_it_pending(self):
        """Deux bons non armés : une ligne du mouvement de A posée sur B, où
        une carte la termine. A passé par le cariste sur le type de la sortie
        armée : rien n'est refusé, la ligne reste à scanner à la validation de
        A (relecture 30, tâche 462)."""
        line = self._marked_unarmed_line(mark=False)
        home = line.picking_id
        elsewhere = self._marked_unarmed_line(mark=False).picking_id
        line.sudo().picking_id = elsewhere
        line.qty_picked = line.quantity
        line.sudo().barcode_scan_state = "done_forced"
        home.with_user(self.cariste).picking_type_id = self.picking.picking_type_id
        self._assert_refused_at_validation(home, line)

    def test_a_finished_move_on_a_backorder_armed_since_is_pending(self):
        """Le reliquat vide d'un bon non armé, passé par le cariste sur le type
        de la sortie armée, puis le mouvement « terminé » du bon d'origine
        passé sur ce reliquat : la marque, prise hors de la règle armée, n'y
        vaut pas (relecture 31, tâche 462)."""
        line = self._marked_unarmed_line()
        home = line.picking_id
        backorder = home.with_user(self.cariste)._create_backorder_picking()
        self.assertEqual(backorder.backorder_id, home)
        backorder.picking_type_id = self.picking.picking_type_id
        line.move_id.with_user(self.cariste).write({"picking_id": backorder.id})
        self._assert_refused_at_validation(backorder, line)

    def test_a_finished_line_moved_to_a_backorder_armed_since_loses_the_mark(self):
        """La ligne « terminée » d'un bon non armé, passée seule sur un
        mouvement de son reliquat armé depuis : la marque tombe, comme pour le
        mouvement (relecture 40, décision du lead du 04/11/2026)."""
        line = self._marked_unarmed_line()
        home = line.picking_id
        backorder = home.with_user(self.cariste)._create_backorder_picking()
        backorder.picking_type_id = self.picking.picking_type_id
        move = line.move_id.copy({"picking_id": backorder.id})
        line.with_user(self.cariste).write({"move_id": move.id, "picking_id": backorder.id})
        self.assertFalse(line.barcode_scanned)
        self.assertNotEqual(line.barcode_scan_state, "done_forced")

    def test_odoo_backorder_keeps_the_marked_lines(self):
        """Le reliquat d'Odoo emporte un mouvement aux lignes marquées vers
        son bon reliquat : rien n'est refusé, la marque suit."""
        other = self._second_move()
        other.move_line_ids.qty_picked = 1
        other.move_line_ids.sudo().barcode_scanned = True
        self.picking.with_user(self.cariste)._create_backorder(backorder_moves=other)
        backorder = other.picking_id
        self.assertEqual(backorder.backorder_id, self.picking)
        self.assertEqual(other.move_line_ids.picking_id, backorder)
        self.assertTrue(other.move_line_ids.barcode_scanned)
        # La marque, prise sur la sortie, vaut sur son reliquat (tâche 462).
        self.assertEqual(other.move_line_ids.wms_mark_picking_id, self.picking)
        self.assertFalse(self._pending(backorder) & other.move_line_ids)

    def test_migration_gives_open_armed_marks_their_transfer(self):
        """La migration 20.0.2.7.0 pose le bon de la marque sur les lignes
        marquées des sorties armées ouvertes ; une ligne marquée d'un bon non
        armé, ou d'un bon annulé, reste sans bon (tâche 462)."""
        self._scan_on_screen(self.line)
        unarmed = self._marked_unarmed_line()
        cancelled = self._marked_unarmed_line(mark=False)
        cancelled.picking_id.picking_type_id = self.picking.picking_type_id
        self._scan_on_screen(cancelled)
        lines = self.line | unarmed | cancelled
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_picking SET state = 'cancel' WHERE id = %s",
            [cancelled.picking_id.id],
        )
        self.env.cr.execute(
            "UPDATE stock_move_line SET wms_mark_picking_id = NULL WHERE id IN %s",
            [tuple(lines.ids)],
        )
        self.env.invalidate_all()
        spec = importlib.util.spec_from_file_location("wms_scan_enforce_mig_2_7", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.migrate(self.env.cr, "20.0.2.6.5")
        self.env.invalidate_all()
        self.assertEqual(self.line.wms_mark_picking_id, self.picking)
        self.assertFalse(unarmed.wms_mark_picking_id)
        self.assertFalse(cancelled.wms_mark_picking_id)

    def test_stock_user_may_clear_a_scan_mark(self):
        self.line.write({"barcode_scanned": True})
        self.line.with_user(self.cariste).write({"barcode_scanned": False})
        self.assertFalse(self.line.barcode_scanned)

    def test_sudo_code_marks_the_scan(self):
        self.line.with_user(self.office_user).sudo().write({"barcode_scanned": True})
        self.assertTrue(self.line.barcode_scanned)
