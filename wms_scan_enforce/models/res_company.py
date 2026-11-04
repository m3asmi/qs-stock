# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import models

from .stock_picking_type import WMS_ARMING_JUDGED, WMS_ARMING_JUDGED_TOKEN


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
        if not becoming:
            return super().write(vals)
        # Ses types de sortie, déjà cochés ou armés ici, deviennent appliqués :
        # l'armement se juge sur eux tous, une fois (relecture 36).
        picking_types = (
            self.env["stock.picking.type"]
            .sudo()
            .with_context(active_test=False, **{WMS_ARMING_JUDGED: WMS_ARMING_JUDGED_TOKEN})
        )
        outgoing = picking_types.search(
            [("code", "=", "outgoing"), ("company_id", "in", becoming.ids)]
        )

        def arm():
            result = super(ResCompany, self).write(vals)
            picking_types._wms_arm_outgoing_scan(becoming)
            return result

        return picking_types._wms_judge_arming(outgoing, arm)
