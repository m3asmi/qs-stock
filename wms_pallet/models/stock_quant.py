# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import models
from odoo.fields import Domain

# Colis qui entrent en quarantaine pendant la validation de leur réception :
# la palette n'est marquée qu'une fois la réception faite, mais Odoo relance la
# réservation des sorties en attente avant (``_trigger_assign``). Le contexte
# ne peut qu'écarter davantage de stock, jamais en rendre.
QUARANTINE_PACKAGES_KEY = "wms_quarantine_package_ids"


class StockQuant(models.Model):
    _inherit = "stock.quant"

    def _wms_quarantined_package_ids(self):
        """Colis des palettes en quarantaine, et ceux qui y entrent."""
        package_ids = set(self.env.context.get(QUARANTINE_PACKAGES_KEY) or ())
        package_ids.update(
            self.env["wms.pallet"]
            .sudo()
            .search([("wms_quarantined", "=", True), ("package_id", "!=", False)])
            .package_id.ids
        )
        return package_ids

    def _get_gather_domain(
        self, product_id, location_id, lot_id=None, package_id=None, owner_id=None, strict=False
    ):
        """Une palette en quarantaine n'est réservée que depuis sa zone.

        Décision du 11 octobre 2026. La recherche large (``strict=False``) est
        celle de la réservation et de la disponibilité : ses quants y sont
        écartés, sauf quand la source est la zone de quarantaine elle-même
        (libération, retour au client). La recherche stricte, celle des
        mouvements faits, reste entière : le stock suit toujours ses quants.
        La réservation chaînée, stricte elle aussi, est filtrée en amont
        (``stock.move._get_available_move_lines``).
        """
        domain = super()._get_gather_domain(
            product_id, location_id, lot_id, package_id, owner_id, strict
        )
        if strict or location_id._wms_is_quarantine_area():
            return domain
        package_ids = self._wms_quarantined_package_ids()
        if not package_ids:
            return domain
        return domain & (
            Domain("package_id", "=", False)
            | Domain("package_id", "not in", list(package_ids))
        )
