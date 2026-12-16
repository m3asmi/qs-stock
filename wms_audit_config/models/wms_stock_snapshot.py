# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import api, models


class WmsStockSnapshot(models.Model):
    """Câble le jour du snapshot sur le jour métier (INV-135, TASK-085).

    ``wms_stock_snapshot`` date ses relevés et clôture chaque jour dans le
    fuseau ``_wms_snapshot_tz`` (partenaire de la société, utilisateur, UTC).
    Avec ``wms_audit_config`` installé, ce fuseau devient le fuseau de clôture
    de la société : la date du relevé et le dernier instant qu'il inclut
    suivent alors la fin du jour métier.
    """

    _inherit = "wms.stock.snapshot"

    @api.model
    def _wms_snapshot_tz(self):
        """La date du relevé et sa borne suivent le fuseau de clôture."""
        return self.env.company._wms_resolve_closing_tz()
