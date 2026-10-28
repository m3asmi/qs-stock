# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
import base64

from odoo.tests import freeze_time

from .common import at
from .common_alert import LotRecallAlertCommon

ATTESTATION = base64.b64encode(b"%PDF-1.4 destruction attestation").decode()


class LotRecallCaseCommon(LotRecallAlertCommon):
    """The case of CM-13 and MA-3: the flour lot M1 (2 000 received at 7 h) made the bread
    lots F1 (1 000) at 8 h and F2 (400) at 8 h 30. F1 went to three customers at 9 h:
    300 to Grocer One's depot, 250 to Grocer Two, 150 to Grocer Three; 300 are left in
    stock."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.customer_3 = cls.env["res.partner"].create({"name": "Grocer Three"})
        cls.lot_m1 = cls._lot("M1", cls.flour)
        cls._receive(cls.lot_m1, 2000, cls.supplier_1, at(7))
        cls.lot_f1 = cls._lot("F1", cls.bread)
        cls.lot_f2 = cls._lot("F2", cls.bread)
        cls._produce([(cls.lot_m1, 500)], (cls.lot_f1, 1000), at(8))
        cls._produce([(cls.lot_m1, 200)], (cls.lot_f2, 400), at(8, 30))
        cls.delivery_one = cls._deliver([(cls.lot_f1, 300)], cls.address_1, at(9))
        cls.delivery_two = cls._deliver([(cls.lot_f1, 250)], cls.customer_2, at(9, 10))
        cls.delivery_three = cls._deliver([(cls.lot_f1, 150)], cls.customer_3, at(9, 20))

    def _open(self, alert, user=None, when=None):
        """The recall opened from `alert` by `user` (the manager) at `when` (11 h)."""
        with freeze_time(when or at(11)):
            action = alert.with_user(user or self.manager).action_open_recall()
        return self.env["qs.lot.recall"].browse(action["res_id"])

    def _line(self, recall, lot=None):
        return recall.line_ids.filtered(lambda line: line.lot_id == (lot or self.lot_f1))

    def _destroy(self, recall, customer, quantity, lot=None, user=None, when=None, **vals):
        """A destruction at `customer` recorded by `user` (the manager) at `when` (13 h)."""
        with freeze_time(when or at(13)):
            wizard = (
                self.env["qs.lot.recall.destroy"]
                .with_user(user or self.manager)
                .create(
                    {
                        "recall_id": recall.id,
                        "line_id": self._line(recall, lot).id,
                        "partner_id": customer.id,
                        "quantity": quantity,
                        "attestation": ATTESTATION,
                        "attestation_name": "attestation.pdf",
                        **vals,
                    }
                )
            )
            wizard.action_confirm()
        return recall.destruction_ids.sorted("id")[-1:]

    def _unrecovered(self, recall, quantity, justification, lot=None, user=None, **vals):
        return (
            self.env["qs.lot.recall.unrecovered"]
            .with_user(user or self.manager)
            .create(
                {
                    "recall_id": recall.id,
                    "lot_id": (lot or self.lot_f1).id,
                    "quantity": quantity,
                    "justification": justification,
                    **vals,
                }
            )
        )

    def _close(self, recall, user=None, when=None):
        with freeze_time(when or at(15)):
            recall.with_user(user or self.executive).action_close()

    def _figures(self, recall, lot=None):
        """(distributed, returned, destroyed, unrecovered, gap) of the lot's line, read
        again from the database."""
        self.env.invalidate_all()
        line = self._line(recall, lot)
        return (
            line.qty_distributed,
            line.qty_returned,
            line.qty_destroyed,
            line.qty_unrecovered,
            line.qty_gap,
        )

    def _closed_elsewhere(self, recall):
        """Stands for a closing another transaction committed after this one read `recall`
        open: its row in the database says closed, what this transaction read says open."""
        self.assertEqual(recall.state, "open")
        self.env.cr.execute("UPDATE qs_lot_recall SET state = 'closed' WHERE id = %s", [recall.id])

    def _refused(self, exception, call):
        """Run `call` without a savepoint: what it wrote before failing stays visible to
        the assertions that follow (assertRaises would roll it back and hide it)."""
        try:
            call()
        except exception as error:
            return error
        self.fail(f"{exception.__name__} not raised")
