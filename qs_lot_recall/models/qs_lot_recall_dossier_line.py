# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models

DIRECTIONS = [
    ("lot", "The Lot"),
    ("upstream", "Upstream"),
    ("downstream", "Downstream"),
    ("customer", "Customer"),
]


class QsLotRecallDossierLine(models.Model):
    _name = "qs.lot.recall.dossier.line"
    _description = "Lot Traceability Dossier Line"
    # A selection sorts by its position in the list (Odoo 20.0).
    _order = "dossier_id, direction, date, id"

    dossier_id = fields.Many2one(
        "qs.lot.recall.dossier",
        string="Dossier",
        required=True,
        readonly=True,
        index=True,
        ondelete="cascade",
    )
    direction = fields.Selection(
        DIRECTIONS,
        required=True,
        readonly=True,
        help="The Lot: a transfer of the lot itself. Upstream: a lot consumed to produce "
        "it, or a receipt of that lot from a supplier. Downstream: a lot produced from "
        "it. Customer: a customer of the lot or of a lot produced from it.",
    )
    lot_id = fields.Many2one(
        "stock.lot", string="Lot", required=True, readonly=True, index=True, ondelete="restrict"
    )
    product_id = fields.Many2one(
        "product.product", string="Product", required=True, readonly=True, ondelete="restrict"
    )
    uom_id = fields.Many2one(related="product_id.uom_id", string="Unit")
    quantity = fields.Float(
        digits="Product Unit",
        readonly=True,
        help="The Lot: quantity of the transfer. Upstream: quantity consumed (line "
        "without transfer) or received (line of a receipt). Downstream: quantity "
        "produced. Customer: quantity delivered, net of returns.",
    )
    partner_id = fields.Many2one(
        "res.partner",
        string="Partner",
        readonly=True,
        ondelete="restrict",
        help="Supplier of a receipt or of a consumed lot; customer of a delivery.",
    )
    partner_shipping_id = fields.Many2one(
        "res.partner", string="Delivery Address", readonly=True, ondelete="restrict"
    )
    picking_id = fields.Many2one(
        "stock.picking", string="Transfer", readonly=True, ondelete="restrict"
    )
    picking_type_id = fields.Many2one(related="picking_id.picking_type_id")
    date = fields.Datetime(readonly=True)
    lot_ref = fields.Char(
        string="Lot Reference",
        readonly=True,
        help="Reference of the lot (the supplier's lot), as it was when the dossier was "
        "assembled.",
    )
    lot_properties = fields.Text(
        readonly=True,
        help="Properties of the lot (origin, production date...), as displayed when the "
        "dossier was assembled.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        self.env["qs.lot.recall.dossier"]._qs_check_assembly()
        return super().create(vals_list)

    def action_lot_dossier(self):
        """Assemble the dossier of the line's lot and open it."""
        self.ensure_one()
        return self.lot_id.action_qs_lot_recall_dossier()
