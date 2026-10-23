# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models


class ResCompany(models.Model):
    _inherit = "res.company"

    def write(self, vals):
        """Une société qui devient 3PL voit les réceptions et livraisons de ses
        entrepôts réservées au client, une fois, comme à l'installation. Celle
        qui cesse de l'être les rend au comportement d'Odoo."""
        becoming = leaving = self.browse()
        if "wms_3pl" in vals:
            if vals["wms_3pl"]:
                becoming = self.filtered(lambda company: not company.wms_3pl)
            else:
                leaving = self.filtered("wms_3pl")
        result = super().write(vals)
        warehouses = self.env["stock.warehouse"].sudo().with_context(active_test=False)
        if becoming:
            warehouses.search(
                [("company_id", "in", becoming.ids)]
            )._restrict_client_picking_types_to_owner()
        if leaving:
            warehouses.search(
                [("company_id", "in", leaving.ids)]
            )._release_client_picking_types()
        return result
