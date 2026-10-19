# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import freeze_time, tagged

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
