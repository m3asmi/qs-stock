# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import logging

from odoo import api, models

from odoo.addons.qs_lot_hold.models.stock_lot import DECISION_RULES
from odoo.addons.qs_stock_reservation.models.stock_reservation import _odoo_own_path

_logger = logging.getLogger(__name__)


class StockLot(models.Model):
    _inherit = "stock.lot"

    def _qs_apply_decision(self, decision_type, reason, own_companies=False):
        """A hold or block of a lot a stock commitment reserves, by a user (also
        a recall) or automatic (customer return, operation type, missing
        certificates): the decision frees the commitment's reservation of the
        lot as Odoo frees one the stock no longer covers, and the commitment
        records it. The removal-date cron leaves a committed lot alone
        (_qs_expired_lots_to_block)."""
        allowed, target, _group = DECISION_RULES[decision_type]
        # Only the lots this decision changes (as qs_lot_hold filters them).
        lots = self.filtered(lambda lot: lot.qs_hold_state in allowed)
        committed = lots._qs_committed_lines() if target != "available" else None
        if not committed:
            return super()._qs_apply_decision(decision_type, reason, own_companies)
        # The reserved lines of these lots, by their move: with own_companies,
        # qs_lot_hold leaves those of other companies in place.
        reserved = committed.reservation_id.move_id.move_line_ids.filtered(
            lambda line: line.lot_id in lots
        )
        move_of_line = {line.id: line.move_id.id for line in reserved}
        # The decision deletes only the open lines of these lots (qs_lot_hold);
        # the commitment's own path lets them go.
        with _odoo_own_path(self.env.cr):
            res = super()._qs_apply_decision(decision_type, reason, own_companies)
        freed_move_ids = {
            move_of_line[line_id] for line_id in set(reserved.ids) - set(reserved.exists().ids)
        }
        # Only the commitments this decision freed record it.
        freed = committed.filtered(
            lambda line: line.reservation_id.move_id.id in freed_move_ids
        )
        if freed:
            label = dict(
                self.env["qs.stock.lot.hold.decision"]._fields["decision_type"]
                ._description_selection(self.env)
            )[decision_type]
            freed._qs_notify_freed_reservation(reason=f"{label}: {reason}")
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
