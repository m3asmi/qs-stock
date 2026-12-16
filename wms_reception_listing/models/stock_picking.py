# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models


class StockPicking(models.Model):
    _inherit = "stock.picking"

    def action_cancel(self):
        """Le bouton passe par les mouvements (``StockMove._action_cancel``) ;
        reste la réception sans mouvement, que le cœur annule directement."""
        result = super().action_cancel()
        self._wms_cancel_listing_receptions()
        return result

    def _wms_cancel_listing_receptions(self):
        """Annuler la réception d'un listing annule ce qu'elle attendait.

        Décision du 11 octobre 2026 : voir ``_wms_reception_cancelled``, qui
        est idempotente — chaque chemin d'annulation peut l'appeler.
        """
        for picking in self.filtered(lambda picking: picking.state == "cancel"):
            listing = picking._wms_origin_listing()
            if listing:
                listing._wms_reception_cancelled(picking)

    def _wms_origin_listing(self):
        """Le listing de la réception, ou de celle dont elle est le reliquat."""
        self.ensure_one()
        origin = self
        while origin.backorder_id:
            origin = origin.backorder_id
        # Qui peut annuler la réception en subit les suites : le listing, ses
        # lignes et ses palettes se mettent à jour même sans droit d'écriture
        # sur eux (finance, achats). Le serveur seul pose ces états.
        return (
            self.env["wms.reception.listing"]
            .sudo()
            .search([("picking_id", "=", origin.id)], limit=1)
        )
