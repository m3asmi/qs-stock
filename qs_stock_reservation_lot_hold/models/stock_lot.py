# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import logging

from odoo import api, models

from odoo.addons.qs_lot_hold.models.stock_lot import DECISION_RULES
from odoo.addons.qs_stock_reservation.models.stock_reservation import _odoo_own_path

_logger = logging.getLogger(__name__)


class StockLot(models.Model):
    _inherit = "stock.lot"

    def _qs_decide(self, decision_type, reason):
        """A user's hold or block (also a recall) of a lot a stock commitment
        reserves: the decision frees the commitment's reservation of the lot as
        Odoo frees one the stock no longer covers, and the commitment records
        it. The removal-date cron is no user decision: it leaves a committed
        lot alone (_qs_expired_lots_to_block)."""
        _allowed, target, _group = DECISION_RULES[decision_type]
        if target == "available":
            return super()._qs_decide(decision_type, reason)
        # sudo: whoever holds the lot may not read the commitments.
        committed = self._qs_committed_lines()
        if not committed:
            return super()._qs_decide(decision_type, reason)
        # The decision deletes only the lines of these lots (qs_lot_hold);
        # the commitment's own path lets them go.
        with _odoo_own_path(self.env.cr):
            res = super()._qs_decide(decision_type, reason)
        label = dict(
            self.env["qs.stock.lot.hold.decision"]._fields["decision_type"]
            ._description_selection(self.env)
        )[decision_type]
        committed._qs_notify_freed_reservation(reason=f"{label}: {reason}")
        return res

    @api.model
    def _qs_expired_lots_to_block(self):
        # The cron runs as the superuser, past the commitment's guard: it would
        # free the commitment unrecorded. A committed lot stays for a person
        # to decide, reported in the log.
        lots = super()._qs_expired_lots_to_block()
        committed = (
            lots._qs_committed_lines().reservation_id.move_id.move_line_ids.lot_id & lots
        )
        for lot in committed:
            _logger.warning(
                "Lot %s is past its removal date but reserved by a stock "
                "commitment: not blocked.",
                lot.display_name,
            )
        return lots - committed

    def _qs_committed_lines(self):
        """Committed lines whose reservation holds one of these lots (sudo)."""
        return (
            self.env["qs.stock.commitment.line"]
            .sudo()
            .search(
                [
                    ("state", "=", "committed"),
                    ("reservation_id.move_id.move_line_ids.lot_id", "in", self.ids),
                ]
            )
        )
