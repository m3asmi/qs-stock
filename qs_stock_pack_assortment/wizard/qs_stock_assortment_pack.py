# Copyright 2026 Qamar Soft
# License LGPL-3 or later (https://www.gnu.org/licenses/lgpl).
from odoo import api, fields, models


class QsStockAssortmentPack(models.TransientModel):
    _name = "qs.stock.assortment.pack"
    _description = "Put in Assortment Cartons"

    picking_id = fields.Many2one("stock.picking", string="Transfer", required=True)
    company_id = fields.Many2one(related="picking_id.company_id")
    product_tmpl_ids = fields.Many2many(
        "product.template", string="Products", compute="_compute_product_tmpl_ids"
    )
    assortment_id = fields.Many2one(
        "qs.stock.pack.assortment",
        string="Assortment",
        required=True,
        compute="_compute_assortment_id",
        store=True,
        readonly=False,
        domain="[('product_tmpl_id', 'in', product_tmpl_ids), ('company_id', '=', company_id)]",
    )

    @api.depends("picking_id")
    def _compute_product_tmpl_ids(self):
        for wizard in self:
            wizard.product_tmpl_ids = wizard.picking_id.move_ids.product_id.product_tmpl_id

    @api.depends("picking_id")
    def _compute_assortment_id(self):
        """The only assortment of the transfer's products, or the only one of its customer."""
        for wizard in self:
            picking = wizard.picking_id
            assortments = self.env["qs.stock.pack.assortment"].search(
                [
                    ("product_tmpl_id", "in", picking.move_ids.product_id.product_tmpl_id.ids),
                    ("company_id", "=", picking.company_id.id),
                ]
            )
            partner = picking.partner_id.commercial_partner_id
            own = assortments.filtered(
                lambda a, p=partner: p and a.partner_id.commercial_partner_id == p
            )
            if len(assortments) > 1 and len(own) == 1:
                assortments = own
            wizard.assortment_id = assortments if len(assortments) == 1 else False

    def action_pack(self):
        self.ensure_one()
        picking = self.picking_id.with_company(self.picking_id.company_id)
        cartons = picking._qs_pack_assortment(self.assortment_id)
        action = picking.action_qs_view_cartons()
        incomplete = [
            entry
            for entry in picking._qs_packing_list()["cartons"]
            if entry["carton"] in cartons and not entry["complete"]
        ]
        if not incomplete:
            return action
        # The rest is signalled at once: a sticky warning, then the cartons.
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "warning",
                "sticky": True,
                "message": self.env._(
                    "%(full)s full cartons and %(incomplete)s incomplete carton(s), with their "
                    "pieces: %(cartons)s.",
                    full=len(cartons) - len(incomplete),
                    incomplete=len(incomplete),
                    cartons=", ".join(
                        "%s (%s)" % (entry["carton"].name, entry["quantity_text"])
                        for entry in incomplete
                    ),
                ),
                "next": action,
            },
        }
