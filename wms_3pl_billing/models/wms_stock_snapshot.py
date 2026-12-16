# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import _, api, models


class WmsStockSnapshot(models.Model):
    _inherit = "wms.stock.snapshot"

    @api.model
    def _wms_may_regenerate_monthly_snapshot(self):
        """La facturation reprend aussi un relevé mensuel (décision du 2026-10-03).

        La reprise ne fait que recalculer depuis l'historique des mouvements,
        sans toucher aux quantités : l'ouvrir à la facturation ne lui donne
        aucune prise sur le stock.
        """
        return super()._wms_may_regenerate_monthly_snapshot() or (
            self.env.user.has_group("wms_3pl_billing.group_resp_admin")
        )

    @api.model
    def _wms_regenerate_refusal_message(self):
        return _(
            "Seul un gestionnaire de stock ou un administrateur de facturation "
            "peut reprendre un relevé mensuel : c'est une pièce de facturation."
        )
