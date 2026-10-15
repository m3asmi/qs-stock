# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    qs_recall_lot_count = fields.Integer(
        string="Lots",
        compute="_compute_qs_recall_lot_count",
        groups="stock.group_stock_user",
    )

    def _compute_qs_recall_lot_count(self):
        counts = dict(
            self.env["stock.move.line"]._read_group(
                [
                    ("picking_id", "in", self._origin.ids),
                    ("state", "=", "done"),
                    ("lot_id", "!=", False),
                ],
                ["picking_id"],
                ["lot_id:count_distinct"],
            )
        )
        for picking in self:
            picking.qs_recall_lot_count = counts.get(picking._origin, 0)

    def action_qs_lot_recall_lots(self):
        """The lots done in this transfer, each with its quantity and opening its
        traceability dossier (ST-2.2.5)."""
        self.ensure_one()
        lots = (
            self.env["stock.move.line"]
            .search(
                [("picking_id", "=", self.id), ("state", "=", "done"), ("lot_id", "!=", False)]
            )
            .lot_id
        )
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Lots of %(transfer)s", transfer=self.name),
            "res_model": "stock.lot",
            "views": [
                (self.env.ref("qs_lot_recall.stock_lot_view_list_transfer").id, "list"),
                (False, "form"),
            ],
            "domain": [("id", "in", lots.ids)],
            "context": {"qs_lot_recall_picking_id": self.id, "create": False},
        }
