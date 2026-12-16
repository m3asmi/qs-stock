# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (http://www.gnu.org/licenses/lgpl.html).
from odoo import api, models

# Valeur de ``wms_zone_defer_line_check`` posée par stock.move._action_assign.
# Objet propre au processus : un contexte venu d'un client (RPC) ne peut pas le
# porter, la clé seule ne reporte donc jamais le contrôle.
DEFER_LINE_CHECK = object()


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    @api.constrains("location_dest_id", "product_id", "result_package_id")
    def _check_zone_category_compatibility_line(self):
        """Constrains on move-line dest: fires on user/portal edits of location_dest_id.

        Le colis de destination compte aussi : la palette qui arrive, donc la
        catégorie sanitaire contrôlée, se lit sur ``result_package_id``.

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

        Un refus est consigné avant de remonter (``_wms_check_zone_line``).
        """
        if self.env.context.get("wms_zone_defer_line_check") is DEFER_LINE_CHECK:
            return  # stock.move._action_assign contrôle après super().
        for line in self:
            line.move_id._wms_check_zone_line(line)
