# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La colonne « Palette » de l'import impose la palette, jusqu'à la réservation.

Recette client du 08/11 : deux fichiers HVER-10 × 40, « Palette » PAL-00015 et
PAL-00016 ; chaque demande a reçu l'autre palette. Décision du 09/11 : une
palette nommée est imposée, jamais remplacée en silence (invariants I1–I12 de
la spécification de la tâche).
"""

from datetime import date

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests.common import tagged

from .common import HEADER, OutboundRequestCase
from .test_urgent_change import APPROVE, LINE_ENTRY, _user


@tagged("at_install", "-post_install")
class TestImportPalletImposed(OutboundRequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product_h = cls._make_product("Article HVER 473", "HVER-473")
        # PAL-15 porte la DLC la plus lointaine : sans palette imposée, FEFO
        # servirait PAL-16 à la demande qui nomme PAL-15 (la recette du 08/11).
        cls.pal_15 = cls._named_pallet(
            cls.product_h, 40, cls.alpha, "PAL-T473-00015", date(2027, 3, 1)
        )
        cls.pal_16 = cls._named_pallet(
            cls.product_h, 40, cls.alpha, "PAL-T473-00016", date(2027, 2, 1)
        )

    @classmethod
    def _named_pallet(cls, product, cartons, owner, name, expiry, lot=None):
        pallet = cls._make_pallet(
            product, cartons, owner=owner, expiry_date=expiry, lot=lot, name=name
        )
        pallet.name = name
        return pallet

    def _request_for(self, *rows, owner=None, strategy=None, pallet=None):
        request = self._make_request(owner=owner, strategy=strategy, pallet=pallet)
        lines = [list(HEADER)]
        for pallet_ref, quantity, *rest in rows:
            lot_name = rest[0] if rest else ""
            code = rest[1] if len(rest) > 1 else "HVER-473"
            lines.append(
                ["REF-473", code, "HVER", quantity, "carton", pallet_ref, lot_name, ""]
            )
        return self._import(request, lines)

    def _reserved_packages(self, move):
        return move.move_line_ids.mapped("package_id")

    # ------------------------------------------------------------------
    # I2, I3, I9 — la recette du 08/11
    # ------------------------------------------------------------------
    def test_each_file_gets_its_pallet_down_to_the_reservation(self):
        request_15 = self._request_for((self.pal_15.name, 40))
        request_16 = self._request_for((self.pal_16.name, 40))
        line_15 = request_15.line_ids
        self.assertEqual(line_15.state, "accepted")
        self.assertEqual(line_15.pallet_ref, self.pal_15.name)
        self.assertEqual(line_15.pallet_id, self.pal_15)
        self.assertEqual(request_16.line_ids.pallet_id, self.pal_16)

        picking_15 = request_15.action_generate_picking()
        self.assertEqual(line_15.proposed_pallet_ids, self.pal_15)
        move_15 = picking_15.move_ids
        self.assertEqual(move_15.wms_restrict_pallet_id, self.pal_15)
        self.assertEqual(self._reserved_packages(move_15), self.pal_15.package_id)
        self.assertEqual(move_15.quantity, 40)

        picking_16 = request_16.action_generate_picking()
        move_16 = picking_16.move_ids
        self.assertEqual(self._reserved_packages(move_16), self.pal_16.package_id)
        self.assertEqual(move_16.quantity, 40)
        self.assertFalse(picking_15.wms_native_topup)

    def test_the_client_reference_resolves_the_pallet(self):
        self.pal_15.client_ref = "CLI-PAL-473"
        request = self._request_for(("  CLI-PAL-473 ", 10))
        self.assertEqual(request.line_ids.state, "accepted")
        self.assertEqual(request.line_ids.pallet_id, self.pal_15)

    # ------------------------------------------------------------------
    # I4 — rejets qui nomment la palette
    # ------------------------------------------------------------------
    def _assert_rejected_naming(self, request, name):
        line = request.line_ids
        self.assertEqual(line.state, "rejected")
        self.assertTrue(line.rejection_reason.startswith("unavailable:"))
        self.assertIn(name, line.rejection_reason)
        self.assertFalse(line.quantity)

    def test_a_pallet_of_another_client_is_rejected(self):
        foreign = self._named_pallet(
            self.product_h, 40, self.gamma, "PAL-T473-GAMMA", date(2027, 1, 1)
        )
        request = self._request_for((foreign.name, 10))
        self._assert_rejected_naming(request, foreign.name)
        self.assertFalse(request.line_ids.pallet_id)

    def test_an_unknown_or_approximate_pallet_is_rejected(self):
        for reference in ("PAL-T473-99999", "pal-t473-00015", "PAL-T473-0001"):
            with self.subTest(reference=reference):
                request = self._request_for((reference, 10))
                self._assert_rejected_naming(request, reference)

    def test_an_ambiguous_reference_is_rejected(self):
        self.pal_16.client_ref = self.pal_15.name
        request = self._request_for((self.pal_15.name, 10))
        self._assert_rejected_naming(request, self.pal_15.name)
        self.assertFalse(request.line_ids.pallet_id)

    def test_a_pallet_with_nothing_available_is_rejected(self):
        first = self._request_for((self.pal_15.name, 40))
        first.action_generate_picking()
        second = self._request_for((self.pal_15.name, 10))
        self._assert_rejected_naming(second, self.pal_15.name)

    def test_a_lot_the_pallet_does_not_hold_is_rejected(self):
        lot_1 = self.env["stock.lot"].create(
            {"name": "LOT-473-1", "product_id": self.product_h.id}
        )
        lot_2 = self.env["stock.lot"].create(
            {"name": "LOT-473-2", "product_id": self.product_h.id}
        )
        pal_lot_1 = self._named_pallet(
            self.product_h, 20, self.alpha, "PAL-T473-L1", date(2027, 4, 1), lot=lot_1
        )
        self._named_pallet(
            self.product_h, 20, self.alpha, "PAL-T473-L2", date(2027, 1, 1), lot=lot_2
        )
        refused = self._request_for((pal_lot_1.name, 5, "LOT-473-2"))
        self._assert_rejected_naming(refused, pal_lot_1.name)

        accepted = self._request_for((pal_lot_1.name, 5, "LOT-473-1"))
        line = accepted.line_ids
        self.assertEqual(line.state, "accepted")
        self.assertEqual((line.pallet_id, line.lot_id), (pal_lot_1, lot_1))
        move = accepted.action_generate_picking().move_ids
        self.assertEqual(move.restrict_lot_id, lot_1)
        self.assertEqual(move.wms_restrict_pallet_id, pal_lot_1)
        self.assertEqual(self._reserved_packages(move), pal_lot_1.package_id)
        self.assertEqual(move.move_line_ids.lot_id, lot_1)

    def test_an_unknown_lot_on_a_named_pallet_names_the_pallet(self):
        refused = self._request_for((self.pal_15.name, 5, "LOT-473-INCONNU"))
        self._assert_rejected_naming(refused, self.pal_15.name)
        self.assertIn("LOT-473-INCONNU", refused.line_ids.rejection_reason)

    # ------------------------------------------------------------------
    # I5 — disponible insuffisant : partiel, plafonné à la palette
    # ------------------------------------------------------------------
    def test_a_short_pallet_gives_a_partial_line(self):
        request = self._request_for((self.pal_15.name, 60))
        line = request.line_ids
        self.assertEqual(line.state, "accepted")
        self.assertEqual(line.quantity, 40)
        self.assertEqual(line.quantity_available, 40)
        self.assertTrue(line.is_partial)
        self.assertEqual(line.pallet_id, self.pal_15)

    def test_lines_of_one_file_share_the_cartons_of_a_pallet(self):
        """Deux lots sur la même palette : la seconde ligne ne reçoit que ce
        que la première n'a pas déjà engagé sur cette palette."""
        lot_1 = self.env["stock.lot"].create(
            {"name": "LOT-473-M1", "product_id": self.product_h.id}
        )
        mixed = self._named_pallet(
            self.product_h, 30, self.alpha, "PAL-T473-MIX", date(2027, 5, 1), lot=lot_1
        )
        request = self._request_for((mixed.name, 25, "LOT-473-M1"), (mixed.name, 40))
        first, second = request.line_ids.sorted("sequence")
        self.assertEqual((first.state, first.quantity), ("accepted", 25))
        self.assertEqual((second.state, second.quantity), ("accepted", 5))
        self.assertTrue(second.is_partial)

    # ------------------------------------------------------------------
    # I7 — doublons
    # ------------------------------------------------------------------
    def test_two_pallets_of_one_article_are_not_duplicates(self):
        request = self._request_for(
            (self.pal_15.name, 40),
            (self.pal_16.name, 40),
            (self.pal_15.name, 5),
            ("", 5),
        )
        lines = request.line_ids.sorted("sequence")
        self.assertEqual(
            lines.mapped("state"), ["accepted", "accepted", "rejected", "rejected"]
        )
        self.assertEqual(request.duplicate_count, 2)
        picking = request.action_generate_picking()
        packages = {
            move.wms_restrict_pallet_id: self._reserved_packages(move)
            for move in picking.move_ids
        }
        self.assertEqual(packages[self.pal_15], self.pal_15.package_id)
        self.assertEqual(packages[self.pal_16], self.pal_16.package_id)

    def test_a_line_without_pallet_then_one_with_pallet_are_duplicates(self):
        request = self._request_for(("", 5), (self.pal_15.name, 5))
        first, second = request.line_ids.sorted("sequence")
        self.assertEqual(first.state, "accepted")
        self.assertFalse(first.pallet_id)
        self.assertEqual(second.state, "rejected")
        self.assertTrue(second.rejection_reason.startswith("duplicate:"))

    # ------------------------------------------------------------------
    # I8, I10 — proposition et « Palette précise »
    # ------------------------------------------------------------------
    def test_the_proposal_never_substitutes_a_taken_pallet(self):
        request = self._request_for((self.pal_15.name, 40))
        other = self._make_request(strategy="palette_precise", pallet=self.pal_15)
        self._import(
            other,
            [list(HEADER), ["REF", "HVER-473", "HVER", 40, "carton", "", "", ""]],
        )
        other.action_generate_picking()
        request.action_propose_pallets()
        self.assertFalse(request.line_ids.proposed_pallet_ids)

    def test_a_precise_pallet_strategy_naming_another_pallet_is_refused(self):
        request = self._request_for(
            (self.pal_15.name, 10), strategy="palette_precise", pallet=self.pal_16
        )
        for action in (request.action_propose_pallets, request.action_generate_picking):
            with self.subTest(action=action.__name__), self.assertRaises(UserError) as caught:
                action()
            self.assertIn(self.pal_15.name, str(caught.exception))
            self.assertIn(self.pal_16.name, str(caught.exception))
        self.assertFalse(request.picking_id)

    def test_a_precise_pallet_strategy_naming_the_same_pallet_passes(self):
        request = self._request_for(
            (self.pal_15.name, 10), strategy="palette_precise", pallet=self.pal_15
        )
        move = request.action_generate_picking().move_ids
        self.assertEqual(self._reserved_packages(move), self.pal_15.package_id)

    # ------------------------------------------------------------------
    # I9 — réservation concurrente : partiel, sans substitution
    # ------------------------------------------------------------------
    def test_a_competing_reservation_leaves_the_move_partial(self):
        request = self._request_for((self.pal_15.name, 40))
        other = self._request_for((self.pal_15.name, 30))
        other.action_generate_picking()
        move = request.action_generate_picking().move_ids
        self.assertEqual(move.state, "partially_available")
        self.assertEqual(move.quantity, 10)
        self.assertEqual(self._reserved_packages(move), self.pal_15.package_id)
        move.picking_id.action_assign()
        self.assertEqual(move.quantity, 10)
        self.assertEqual(self._reserved_packages(move), self.pal_15.package_id)
        self.assertFalse(move.picking_id.wms_native_topup)

    # ------------------------------------------------------------------
    # I11 — régénération et modification urgente
    # ------------------------------------------------------------------
    def test_regeneration_after_cancel_keeps_the_pallet(self):
        request = self._request_for((self.pal_15.name, 20))
        picking = request.action_generate_picking()
        picking.action_cancel()
        self.assertEqual(request.state, "draft")
        new_move = request.action_generate_picking().move_ids
        self.assertEqual(request.line_ids.pallet_id, self.pal_15)
        self.assertEqual(new_move.wms_restrict_pallet_id, self.pal_15)
        self.assertEqual(self._reserved_packages(new_move), self.pal_15.package_id)

    def test_an_urgent_change_keeps_the_pallet_of_each_line(self):
        operator = "wms_security.group_cariste"
        requester = _user(self.env, "requester473", operator, LINE_ENTRY)
        approver = _user(self.env, "approver473", operator, APPROVE)
        request = self._request_for((self.pal_15.name, 40), (self.pal_16.name, 40))
        request.action_generate_picking()
        line_15 = request.line_ids.filtered(lambda line: line.pallet_id == self.pal_15)
        change = (
            self.env["wms.outbound.change"]
            .with_user(requester)
            .create(
                {
                    "request_id": request.id,
                    "reason": "Le client réduit la palette 15",
                    "line_ids": [
                        Command.create(
                            {"request_line_id": line_15.id, "new_quantity": 20}
                        )
                    ],
                }
            )
        )
        change.with_user(approver).action_approve()
        self.assertEqual(change.state, "applied")
        self.assertEqual(line_15.pallet_id, self.pal_15)
        self.assertEqual(line_15.quantity, 20)
        moves = request.picking_id.move_ids
        by_pallet = {move.wms_restrict_pallet_id: move for move in moves}
        self.assertEqual(by_pallet[self.pal_15].quantity, 20)
        self.assertEqual(
            self._reserved_packages(by_pallet[self.pal_15]), self.pal_15.package_id
        )
        self.assertEqual(
            self._reserved_packages(by_pallet[self.pal_16]), self.pal_16.package_id
        )

    # ------------------------------------------------------------------
    # I5, I11 — une modification urgente reste dans la palette imposée
    # ------------------------------------------------------------------
    def _urgent_change(self, request, line, vals):
        operator = "wms_security.group_cariste"
        requester = _user(self.env, "requester473b", operator, LINE_ENTRY)
        approver = _user(self.env, "approver473b", operator, APPROVE)
        change = (
            self.env["wms.outbound.change"]
            .with_user(requester)
            .create(
                {
                    "request_id": request.id,
                    "reason": "Le client modifie la ligne de sa palette",
                    "line_ids": [
                        Command.create(dict(vals, request_line_id=line.id))
                    ],
                }
            )
        )
        return change.with_user(approver)

    def test_an_urgent_change_above_the_imposed_pallet_is_refused(self):
        # PAL-16 garde 40 cartons de l'article : le stock du client suffit,
        # la palette imposée non.
        request = self._request_for((self.pal_15.name, 20))
        request.action_generate_picking()
        # La proposition est contrôlée dès sa saisie, puis à l'approbation.
        with self.assertRaisesRegex(UserError, self.pal_15.name):
            self._urgent_change(
                request, request.line_ids, {"new_quantity": 60}
            ).action_approve()
        self.assertEqual(request.line_ids.quantity, 20)

    def test_an_urgent_change_to_a_lot_the_pallet_does_not_hold_is_refused(self):
        lot_1 = self.env["stock.lot"].create(
            {"name": "LOT-473-C1", "product_id": self.product_h.id}
        )
        lot_2 = self.env["stock.lot"].create(
            {"name": "LOT-473-C2", "product_id": self.product_h.id}
        )
        pal_lot_1 = self._named_pallet(
            self.product_h, 20, self.alpha, "PAL-T473-C1", date(2027, 4, 1), lot=lot_1
        )
        self._named_pallet(
            self.product_h, 20, self.alpha, "PAL-T473-C2", date(2027, 1, 1), lot=lot_2
        )
        request = self._request_for((pal_lot_1.name, 10, "LOT-473-C1"))
        request.action_generate_picking()
        self.assertEqual(request.line_ids.pallet_id, pal_lot_1)
        with self.assertRaisesRegex(UserError, pal_lot_1.name):
            self._urgent_change(
                request, request.line_ids, {"new_lot_id": lot_2.id}
            ).action_approve()
        self.assertEqual(request.line_ids.lot_id, lot_1)

    def test_an_urgent_change_within_the_imposed_pallet_passes(self):
        request = self._request_for((self.pal_15.name, 20))
        request.action_generate_picking()
        line = request.line_ids
        change = self._urgent_change(request, line, {"new_quantity": 40})
        change.action_approve()
        self.assertEqual(change.state, "applied")
        self.assertEqual(line.quantity, 40)
        move = request.picking_id.move_ids
        self.assertEqual(move.quantity, 40)
        self.assertEqual(self._reserved_packages(move), self.pal_15.package_id)
