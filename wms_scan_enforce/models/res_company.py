# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models


class ResCompany(models.Model):
    _inherit = "res.company"

    def write(self, vals):
        """Une société qui devient 3PL voit ses types de sortie armés, une fois.

        Comme à l'installation : un type qu'un responsable désarme ensuite le
        reste, aucune écriture ultérieure ne le réarme.
        """
        becoming = self.browse()
        if vals.get("wms_3pl"):
            becoming = self.filtered(lambda company: not company.wms_3pl)
        result = super().write(vals)
        if becoming:
            self.env["stock.picking.type"].sudo().with_context(
                active_test=False
            )._wms_arm_outgoing_scan(becoming)
        return result
