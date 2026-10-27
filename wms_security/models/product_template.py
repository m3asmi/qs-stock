# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models
from odoo.exceptions import UserError


class ProductTemplate(models.Model):
    _inherit = "product.template"

    def write(self, vals):
        # Un lot prend la société de son article par un calcul, sans passer par
        # `stock.lot.write` : la garde du lot (stock_lot.py) est donc tenue ici
        # aussi. sudo : un lot d'une société que l'utilisateur ne voit pas compte.
        guarded = self.env["stock.lot"]
        if "company_id" in vals:
            guarded = (
                self.env["stock.lot"]
                .sudo()
                .search([("product_id.product_tmpl_id", "in", self.ids)])
                ._wms_guarded_lots()
            )
        result = super().write(vals)
        if (
            guarded - guarded._wms_guarded_lots()
            and not self.env["stock.lot"]._wms_may_delete()
        ):
            raise UserError(
                self.env._("Only a stock manager can move a lot out of a 3PL company.")
            )
        return result
