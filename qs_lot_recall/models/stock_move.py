# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models
from odoo.exceptions import UserError


class StockMove(models.Model):
    _inherit = "stock.move"

    # Restrict instead of Odoo's cascade: deleting a product would delete its done moves
    # in the database, past every check of the ORM (MA-2, CM-15).
    product_id = fields.Many2one(ondelete="restrict")

    def unlink(self):
        # Not an ondelete method: stock's unlink deletes the lines of the moves before those
        # run, so a refused batch would still lose the lines of its pending moves. Rights
        # first: the message naming a move is for those who may delete it.
        self.check_access("unlink")
        self._qs_check_not_done()
        return super().unlink()

    def _qs_check_not_done(self):
        """A done move is never deleted, whoever asks, the superuser included (MA-2,
        CM-15): Odoo holds it only through its done lines or a chained move."""
        done = self.filtered(lambda move: move.state == "done")
        if done:
            raise UserError(
                self.env._(
                    "Stock move %(move)s is done: it cannot be deleted, its traceability "
                    "would be lost.",
                    move=done[0].display_name,
                )
            )
