# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Wizard for the client "Entrées du mois / Sorties du mois / Mouvements"
report — a single owner-scoped read of ``stock.move.line``, never a recompute.
"""
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class WmsDashboardMovementWizard(models.TransientModel):
    """Select clients, date range and direction for the movement report."""

    _name = "wms.dashboard.movement.wizard"
    _inherit = ["wms.report.owner.filter"]
    _description = "Movement Report Wizard (Entrées / Sorties / Mouvements)"

    owner_ids = fields.Many2many(
        comodel_name="res.partner",
        relation="wms_dashboard_movement_wizard_owner_rel",
        column1="wizard_id",
        column2="partner_id",
        string="Clients (Owners)",
        help="Show the validated moves of these clients only. Leave empty for all clients.",
    )
    product_id = fields.Many2one(
        comodel_name="product.product",
        string="Product",
        help="Show movements of this article only. Leave empty for all articles.",
    )
    lot_id = fields.Many2one(
        comodel_name="stock.lot",
        string="Lot",
        help="Show movements of this lot only. Leave empty for all lots.",
    )
    date_from = fields.Date(string="From Date", required=True, default=fields.Date.context_today)
    date_to = fields.Date(string="To Date", required=True, default=fields.Date.context_today)
    direction = fields.Selection(
        selection=[
            ("both", "Mouvements (Entrées + Sorties)"),
            ("in", "Entrées"),
            ("out", "Sorties"),
        ],
        default="both",
        required=True,
    )

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for wizard in self:
            if wizard.date_from and wizard.date_to and wizard.date_from > wizard.date_to:
                raise ValidationError(
                    self.env._("'From Date' must be earlier than or equal to 'To Date'.")
                )

    def _report_data(self):
        self.ensure_one()
        return {
            "owner_ids": self.owner_ids.ids,
            "date_from": self.date_from.isoformat(),
            "date_to": self.date_to.isoformat(),
            "direction": self.direction,
            "product_id": self.product_id.id or False,
            "lot_id": self.lot_id.id or False,
        }

    def action_print_pdf(self):
        self.ensure_one()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_movement"
        ).report_action(self, data=self._report_data())

    def action_print_xlsx(self):
        self.ensure_one()
        return self.env.ref(
            "wms_dashboard.action_report_wms_dashboard_movement_xlsx"
        ).report_action(self, data=self._report_data())
