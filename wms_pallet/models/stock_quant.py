# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
from odoo import fields, models
from odoo.fields import Domain

# Colis qui entrent en quarantaine pendant la validation de leur réception :
# la palette n'est marquée qu'une fois la réception faite, mais Odoo relance la
# réservation des sorties en attente avant (``_trigger_assign``). Le contexte
# ne peut qu'écarter davantage de stock, jamais en rendre.
QUARANTINE_PACKAGES_KEY = "wms_quarantine_package_ids"
# Posée uniquement par la réservation automatique d'une sortie 3PL. L'id de
# société sert à évaluer aujourd'hui dans son fuseau, même sous sudo/cron.
OUTBOUND_EXPIRY_COMPANY_KEY = "wms_outbound_expiry_company_id"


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

    def _wms_expired_package_ids(self, company):
        """Colis des palettes expirées selon le jour local de la société."""
        today = fields.Date.context_today(self.with_context(tz=company.tz or "UTC"))
        return set(
            self.env["wms.pallet"]
            .sudo()
            .search(
                [
                    ("company_id", "=", company.id),
                    ("expiry_date", "<", today),
                    ("package_id", "!=", False),
                ]
            )
            .package_id.ids
        )

    def _get_gather_domain(
        self, product_id, location_id, lot_id=None, package_id=None, owner_id=None, strict=False
    ):
        """Écarter les palettes en quarantaine ou expirées des sorties 3PL.

        Décision du 11 octobre 2026. La recherche large (``strict=False``) est
        celle de la réservation et de la disponibilité : ses quants y sont
        écartés, sauf quand la source est la zone de quarantaine elle-même
        (libération, retour au client). La DLC n'est filtrée que sous le
        contexte serveur d'une réservation automatique de sortie 3PL.
        La recherche stricte, celle des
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
        company_id = self.env.context.get(OUTBOUND_EXPIRY_COMPANY_KEY)
        if company_id:
            company = self.env["res.company"].browse(company_id)
            package_ids.update(self._wms_expired_package_ids(company))
        if not package_ids:
            return domain
        return domain & (
            Domain("package_id", "=", False)
            | Domain("package_id", "not in", list(package_ids))
        )
