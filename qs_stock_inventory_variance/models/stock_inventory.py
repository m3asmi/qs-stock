# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models
from odoo.exceptions import UserError

from .stock_quant import FLOW_KEY, cursor_marker


class StockInventory(models.Model):
    _inherit = "stock.inventory"

    qs_variance_line_ids = fields.One2many(
        "qs.stock.inventory.variance", "inventory_id", string="Variances", readonly=True
    )

    def write(self, vals):
        # Any way out of the progress, the buttons or a direct write of the state,
        # keeps the same guard.
        if vals.get("state", "in_progress") != "in_progress":
            self.filtered(lambda campaign: campaign.state == "in_progress")._qs_released_quants()
        return super().write(vals)

    def unlink(self):
        # OCA deletes any draft campaign; the database then unlinks its quants
        # without stock.quant.write. History and pending counts are kept.
        self._qs_check_deletable()
        self._qs_released_quants()._qs_reset_count()
        return super().unlink()

    def action_state_to_in_progress(self):
        # OCA links the campaign's quants (current_inventory_id), which only the
        # campaign's own actions may change.
        with cursor_marker(self.env, FLOW_KEY, True):
            return super().action_state_to_in_progress()

    def action_state_to_done(self):
        quants = self._qs_released_quants()
        with cursor_marker(self.env, FLOW_KEY, True):
            res = super().action_state_to_done()
        quants._qs_reset_count()
        return res

    def action_state_to_draft(self):
        quants = self._qs_released_quants()
        with cursor_marker(self.env, FLOW_KEY, True):
            res = super().action_state_to_draft()
        quants._qs_reset_count()
        return res

    def _qs_check_deletable(self):
        # sudo: the variances count, whatever the user sees.
        kept = self.sudo().filtered("qs_variance_line_ids")
        if kept:
            raise UserError(
                self.env._(
                    "%s has applied variances: a campaign with its history is kept, "
                    "never deleted.",
                    kept[0].display_name,
                )
            )

    def _qs_released_quants(self):
        """The quants these campaigns release when they leave their progress; refused
        while one of them still carries a count: a count entered in a campaign is
        applied in it or cleared, never carried out of it."""
        # sudo: every line of the campaign counts, whatever the user sees.
        quants = self.env["stock.quant"].sudo().search(
            [("current_inventory_id", "in", self.ids)]
        )
        counted = quants.filtered("inventory_quantity_set")
        if counted:
            raise UserError(
                self.env._(
                    "%(campaign)s still has counted lines that are not applied "
                    "(%(lines)s): apply them or clear their count first.",
                    campaign=counted[0].current_inventory_id.display_name,
                    lines=", ".join(quant._qs_line_name() for quant in counted),
                )
            )
        return quants
