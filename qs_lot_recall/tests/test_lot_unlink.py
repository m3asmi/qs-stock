# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import psycopg2

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import freeze_time, tagged
from odoo.tools import mute_logger

from .common import LotRecallCommon, at


@tagged("post_install", "-at_install")
class TestLotRecallUnlink(LotRecallCommon):
    def test_lot_returned_to_supplier_kept(self):
        """CM-15, § 4.4 test 10: a lot received then entirely returned to its supplier,
        its zero quants cleaned, is not deleted, by a storekeeper, the stock manager,
        the administrator or the superuser; its dossier stays complete."""
        lot = self._lot("FLOUR-RET", self.flour)
        receipt = self._receive(lot, 10, self.supplier_1, at(8))
        returned = self._return(receipt, [(lot, 10)], at(9))
        self.assertEqual(returned.location_dest_id, self.supplier_loc)
        # What Odoo's scheduler does: the quants back to zero are deleted, and with
        # them the only native protection of the lot (stock.quant.lot_id, restrict).
        # It selects them by SQL, as the scheduler does in a later transaction: flush.
        self.env.flush_all()
        self.env["stock.quant"]._unlink_zero_quants()
        self.assertFalse(self.env["stock.quant"].search([("lot_id", "=", lot.id)]))
        admin = self.env.ref("base.user_admin")
        for user in (self.clerk, self.stock_manager, admin):
            with self.assertRaisesRegex(UserError, "carries done stock moves"):
                lot.with_user(user).unlink()
        with self.assertRaisesRegex(UserError, "carries done stock moves"):
            lot.sudo().unlink()
        self.assertTrue(lot.exists())
        self.assertEqual(receipt.move_line_ids.lot_id, lot)
        with freeze_time(at(12)):
            action = lot.with_user(self.clerk).action_qs_lot_recall_dossier()
        dossier = self.env["qs.lot.recall.dossier"].browse(action["res_id"])
        self.assertRecordValues(
            dossier.lot_line_ids,
            [
                {"picking_id": receipt.id, "partner_id": self.supplier_1.id, "quantity": 10},
                {"picking_id": returned.id, "partner_id": self.supplier_1.id, "quantity": 10},
            ],
        )
        self.assertRecordValues(
            dossier.with_user(self.clerk), [{"qty_received": 10, "qty_in_stock": 0}]
        )

    def test_lot_created_by_mistake_deleted(self):
        """CM-15, § 4.4 test 10: a lot created by mistake, without any done move, is
        deleted by a storekeeper, with the dossier assembled on it if any."""
        lot = self._lot("FLOUR-TYPO", self.flour)
        lot.with_user(self.clerk).unlink()
        self.assertFalse(lot.exists())
        lot = self._lot("FLOUR-TYPO-2", self.flour)
        action = lot.with_user(self.clerk).action_qs_lot_recall_dossier()
        dossier = self.env["qs.lot.recall.dossier"].browse(action["res_id"])
        self.assertFalse(dossier.line_ids)
        lot.with_user(self.clerk).unlink()
        self.assertFalse(lot.exists())
        self.assertFalse(dossier.exists())

    def test_lot_with_done_line_in_hidden_company_kept(self):
        """CM-15: a lot shared by all companies, received then returned in company B, no
        quant left, is not deleted by the stock manager of company A, who cannot read
        the done lines of B."""
        company_b = self.env["res.company"].create({"name": "Company B"})
        self.env.user.company_ids = [Command.link(company_b.id)]
        env_b = self.env(context=dict(self.env.context, allowed_company_ids=company_b.ids))
        lot = self._lot("FLOUR-SHARED", self.flour)
        receipt = self._receive(lot, 4, self.supplier_1, at(8), env=env_b)
        self._return(receipt, [(lot, 4)], at(9))
        self.env.flush_all()
        self.env["stock.quant"]._unlink_zero_quants()
        self.assertFalse(self.env["stock.quant"].search([("lot_id", "=", lot.id)]))
        manager = self.stock_manager
        self.assertNotIn(company_b, manager.company_ids)
        self.assertFalse(
            self.env["stock.move.line"].with_user(manager).search([("lot_id", "=", lot.id)])
        )
        with self.assertRaisesRegex(UserError, "carries done stock moves"):
            lot.with_user(manager).unlink()
        self.assertTrue(lot.exists())


@tagged("post_install", "-at_install")
class TestDoneMovesKept(LotRecallCommon):
    """MA-2, CM-15 and its provisional rule: a done move and a done move line are never
    deleted, by the ORM or by a database cascade, whoever asks."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A packaging input without lot: no lot holds its moves.
        cls.bag = cls.env["product.product"].create({"name": "Paper Bag", "is_storable": True})

    def _move(self, product, quantity, source, dest, partner=None, done=True):
        """A transfer of `quantity` of `product` (without lot), validated when `done`."""
        picking_type = self.warehouse.out_type_id
        if source == self.supplier_loc:
            picking_type = self.warehouse.in_type_id
        picking = self.env["stock.picking"].create(
            {
                "picking_type_id": picking_type.id,
                "location_id": source.id,
                "location_dest_id": dest.id,
                "partner_id": partner.id if partner else False,
                "move_ids": [
                    Command.create(
                        {
                            "product_id": product.id,
                            "uom_id": product.uom_id.id,
                            "product_uom_qty": quantity,
                            "location_id": source.id,
                            "location_dest_id": dest.id,
                        }
                    )
                ],
            }
        )
        picking.action_confirm()
        if done:
            self._validate_all(picking)
        return picking.move_ids

    @staticmethod
    def _validate_all(picking):
        """Validate `picking` with the whole demand of each move."""
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.move_ids.picked = True
        picking.button_validate()

    def _delete(self, records):
        """The error deleting `records` raises, None when they are deleted. No savepoint:
        whatever the deletion wrote before refusing stays visible."""
        try:
            records.unlink()
        except UserError as error:
            return error
        return None

    def _delete_refused_by_database(self, records):
        """The error deleting `records` raises, None when they are deleted. A savepoint,
        because the database aborts the transaction on the refused statement, as the
        request's rollback does."""
        try:
            with mute_logger("odoo.sql_db"), self.env.cr.savepoint():
                records.unlink()
        except psycopg2.errors.RestrictViolation as error:
            self.env.invalidate_all()
            return error
        self.env.invalidate_all()
        return None

    def test_done_move_without_line_kept(self):
        """A done move no longer holding its done line (move_id stays writable on a done
        line, by a storekeeper too) is not deleted, by the stock manager, the
        administrator or the superuser (a storekeeper cannot delete a move): Odoo held it
        only through that line."""
        receipt = self._move(self.bag, 10, self.supplier_loc, self.stock_loc, self.supplier_1)
        line = receipt.move_line_ids
        self.assertEqual((receipt.state, line.state), ("done", "done"))
        other = self._move(self.bag, 1, self.supplier_loc, self.stock_loc, done=False)
        line.with_user(self.clerk).move_id = other
        self.assertFalse(receipt.move_line_ids)
        # His rights refuse him first: the guard's message is for those who may delete.
        error = self._delete(receipt.with_user(self.clerk))
        self.assertIsInstance(error, AccessError)
        self.assertNotIn("is done", str(error))
        admin = self.env.ref("base.user_admin")
        for user in (self.stock_manager, admin):
            error = self._delete(receipt.with_user(user))
            self.assertIn("is done", str(error))
        error = self._delete(receipt.sudo())
        self.assertIn("is done", str(error))
        self.assertRecordValues(
            receipt,
            [{"state": "done", "partner_id": self.supplier_1.id, "product_uom_qty": 10}],
        )

    def test_refused_batch_deletes_nothing(self):
        """A batch holding a done move is refused before anything is deleted: the line
        of a pending move of the same batch stays (Odoo deletes the lines of the moves
        before their ondelete methods run)."""
        receipt = self._move(self.bag, 10, self.supplier_loc, self.stock_loc, self.supplier_1)
        other = self._move(self.bag, 1, self.supplier_loc, self.stock_loc, done=False)
        receipt.move_line_ids.move_id = other
        pending = self._move(self.bag, 2, self.supplier_loc, self.stock_loc, done=False)
        pending.quantity = 2
        pending_lines = pending.move_line_ids
        self.assertTrue(pending_lines)
        error = self._delete((receipt | pending).sudo())
        self.assertIn("is done", str(error))
        self.assertEqual((receipt | pending).exists(), receipt | pending)
        self.assertEqual(pending_lines.exists(), pending_lines)

    def test_draft_move_deleted(self):
        """A move not done is deleted as before."""
        draft = self._move(self.bag, 3, self.supplier_loc, self.stock_loc, done=False)
        self.assertIsNone(self._delete(draft.with_user(self.stock_manager)))
        self.assertFalse(draft.exists())

    def test_product_with_done_moves_kept(self):
        """An input without lot, received then entirely returned to its supplier, its zero
        quants cleaned (no quant holds the product any more, CM-15's scenario): deleting
        its product or its template, as the superuser, is refused by the database instead
        of deleting its done moves and lines by cascade."""
        receipt = self._move(self.bag, 10, self.supplier_loc, self.stock_loc, self.supplier_1)
        returned = receipt.picking_id._create_return()
        returned.move_ids.product_uom_qty = 10
        returned.action_confirm()
        self._validate_all(returned)
        moves = receipt | returned.move_ids
        lines = moves.move_line_ids
        self.assertEqual(set(moves.mapped("state")) | set(lines.mapped("state")), {"done"})
        self.env.flush_all()
        self.env["stock.quant"]._unlink_zero_quants()
        self.assertFalse(self.env["stock.quant"].search([("product_id", "=", self.bag.id)]))
        for records in (self.bag.sudo(), self.bag.product_tmpl_id.sudo()):
            error = self._delete_refused_by_database(records)
            # ON DELETE RESTRICT; Odoo shows it as a foreign key error: archive instead.
            self.assertIsInstance(error, psycopg2.errors.RestrictViolation, records)
            self.assertTrue(self.bag.exists())
            self.assertEqual(moves.exists(), moves)
            self.assertEqual(lines.exists(), lines)
        self.assertEqual(lines.picking_id.partner_id, self.supplier_1)
        self.assertEqual(lines.mapped("quantity"), [10, 10])
        # Archiving stays allowed.
        self.bag.product_tmpl_id.action_archive()
        self.assertFalse(self.bag.active)

    def test_product_without_move_deleted(self):
        """A product never moved is deleted as before."""
        typo = self.env["product.product"].create({"name": "Typo", "is_storable": True})
        self.assertIsNone(self._delete_refused_by_database(typo.sudo()))
        self.assertFalse(typo.exists())

    def test_product_foreign_keys_restrict(self):
        """The database refuses itself, so that no cascade deletes a move or a move line
        with its product."""
        self.env.cr.execute(
            """
            SELECT cl.relname, fk.confdeltype
              FROM pg_constraint fk
              JOIN pg_class cl ON cl.oid = fk.conrelid
              JOIN pg_attribute att ON att.attrelid = cl.oid AND att.attnum = fk.conkey[1]
             WHERE fk.contype = 'f'
               AND cl.relname IN ('stock_move', 'stock_move_line')
               AND att.attname = 'product_id'
            """
        )
        self.assertEqual(
            dict(self.env.cr.fetchall()), {"stock_move": "r", "stock_move_line": "r"}
        )
