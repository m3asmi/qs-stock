# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import api, models


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.constrains("location_dest_id", "product_id")
    def _check_zone_category_compatibility_line(self):
        """Constrains on move-line dest: fires on user/portal edits of location_dest_id.

        Delegates to the shared pair-check on the parent move so there is a single
        implementation of the incompatibility logic. The explicit _action_assign
        hook on stock.move covers ORM-set values that constrains may skip.

        TASK-054: resolves the line's pallet (via its package, if any) so a
        pallet-specific derogation can be consulted at exactly the point
        where putaway has already resolved the real destination.

        Domain vocabulary: Sanitary derogation (Dérogation sanitaire) on a
        Palette entering a Chambre/Emplacement, checked against the ONSSA
        category Compatibility matrix; an active derogation is an
        Affectation exceptionnelle.
        """
        for line in self:
            line.move_id._wms_check_zone_pair(
                line.product_id,
                line.location_dest_id,
                pallet_ref=line.move_id._wms_resolve_pallet_ref(line),
            )
