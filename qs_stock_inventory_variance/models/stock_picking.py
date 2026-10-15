# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class StockPicking(models.Model):
    _inherit = "stock.picking"

    qs_variance_reason_required = fields.Boolean(
        related="picking_type_id.qs_variance_reason_required"
    )
    qs_variance_reason_id = fields.Many2one(
        "qs.stock.variance.reason",
        string="Reason",
        check_company=True,
        copy=False,
        ondelete="restrict",
        tracking=True,
        help="Why goods enter or leave without an origin document; required by "
        "the operation type to validate the transfer.",
    )

    @api.constrains("qs_variance_reason_id")
    def _check_qs_variance_reason_kept(self):
        if self.filtered(lambda picking: picking.state == "done")._qs_missing_reason():
            raise ValidationError(
                self.env._(
                    "A validated transfer keeps the reason its operation type requires."
                )
            )

    def button_validate(self):
        # Before the backorder and other wizards; stock.move._action_done checks
        # again whatever the path.
        self.filtered(
            lambda picking: picking.state not in ("done", "cancel")
        )._qs_check_variance_reason()
        return super().button_validate()

    def _qs_missing_reason(self):
        """Transfers whose type requires a reason and that have none of their company."""
        return self.filtered(
            lambda picking: picking.picking_type_id.qs_variance_reason_required
            and picking.qs_variance_reason_id.company_id != picking.company_id
        )

    def _qs_check_variance_reason(self):
        missing = self._qs_missing_reason()
        if missing:
            raise UserError(
                self.env._(
                    "%s cannot be validated without a reason: its operation type "
                    "requires one.",
                    ", ".join(missing.mapped("display_name")),
                )
            )
