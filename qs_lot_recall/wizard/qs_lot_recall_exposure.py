# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from datetime import timedelta

from odoo import Command, api, fields, models

EXPOSURE_KINDS = [
    ("present", "In the Location"),
    ("moved", "Moved to Another Location"),
    ("consumed", "Consumed"),
    ("produced", "Produced from an Exposed Lot"),
    ("delivered", "Delivered"),
]


class QsLotRecallExposure(models.TransientModel):
    _name = "qs.lot.recall.exposure"
    _description = "Exposed Lots"

    location_id = fields.Many2one(
        "stock.location",
        string="Location",
        required=True,
        domain="[('usage', '=', 'internal')]",
    )
    date_from = fields.Datetime(
        string="From", required=True, default=lambda self: self._default_date_from()
    )
    date_to = fields.Datetime(string="To", required=True, default=fields.Datetime.now)
    reason = fields.Text(
        string="Reason for the Hold", help="Written in the hold decision of each exposed lot."
    )
    line_ids = fields.One2many(
        "qs.lot.recall.exposure.line", "exposure_id", string="Exposed Lots", readonly=True
    )
    lot_count = fields.Integer(string="Exposed Lot Count", compute="_compute_lot_count")

    @api.model
    def _default_date_from(self):
        return fields.Datetime.now() - timedelta(days=1)

    @api.depends("line_ids.lot_id")
    def _compute_lot_count(self):
        for exposure in self:
            exposure.lot_count = len(exposure.line_ids.lot_id)

    def action_search(self):
        self.ensure_one()
        vals_list = self.location_id._qs_recall_exposure(self.date_from, self.date_to)[1]
        self.line_ids = [Command.clear()] + [Command.create(vals) for vals in vals_list]

    def action_hold_all(self):
        self.ensure_one()
        self.location_id._qs_hold_exposed_lots(self.date_from, self.date_to, self.reason)
        self.action_search()


class QsLotRecallExposureLine(models.TransientModel):
    _name = "qs.lot.recall.exposure.line"
    _description = "Exposed Lot"
    _order = "lot_id, date, id"

    exposure_id = fields.Many2one(
        "qs.lot.recall.exposure",
        string="Exposure",
        required=True,
        index=True,
        ondelete="cascade",
    )
    kind = fields.Selection(EXPOSURE_KINDS, string="Exposure Kind", required=True)
    lot_id = fields.Many2one("stock.lot", string="Lot", required=True, ondelete="cascade")
    product_id = fields.Many2one(related="lot_id.product_id")
    uom_id = fields.Many2one(related="lot_id.product_id.uom_id", string="Unit")
    hold_state = fields.Selection(related="lot_id.qs_hold_state")
    location_id = fields.Many2one("stock.location", string="Location", ondelete="cascade")
    partner_id = fields.Many2one("res.partner", string="Customer", ondelete="cascade")
    quantity = fields.Float(digits="Product Unit")
    date = fields.Datetime()

    def action_lot_dossier(self):
        self.ensure_one()
        return self.lot_id.action_qs_lot_recall_dossier()
