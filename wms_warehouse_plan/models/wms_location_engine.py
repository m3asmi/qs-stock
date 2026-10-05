# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import _, api, models


class WmsLocationEngine(models.AbstractModel):
    """Apply the physical plan at the Location proposal engine boundary.

    The chamber ONSSA category feeds the existing Compatibility matrix.
    """

    _inherit = "wms.location.engine"

    @api.model
    def _wms_base_domain(self):
        """INV-100: inactive positions never enter the candidate window."""
        return super()._wms_base_domain() + [
            ("wms_inactive_reason", "=", False)
        ]

    @api.model
    def _wms_sanitary_domain(self, pallet):
        """Apply the existing matrix to the fail-closed effective category."""
        domain = super()._wms_sanitary_domain(pallet)
        if not domain:
            return domain
        effective_domain = [
            ("wms_effective_zone_category_id", *term[1:])
            if isinstance(term, tuple) and term[0] == "wms_zone_category_id"
            else term
            for term in domain
        ]
        return effective_domain + [
            ("wms_effective_zone_category_id.active", "=", True)
        ]

    @api.model
    def _wms_sanitary_rejection_reasons(self, pallet, location):
        """Explain the same effective category used by the SQL filter."""
        effective_category = location.wms_effective_zone_category_id
        if effective_category and not effective_category.active:
            return [_('catégorie sanitaire inactive')]
        chamber_category = location.wms_chamber_id.wms_zone_category_id
        location_category = location.wms_zone_category_id
        if not chamber_category:
            return super()._wms_sanitary_rejection_reasons(pallet, location)
        if location_category and location_category != chamber_category:
            return [
                _("catégorie sanitaire incohérente entre chambre et emplacement")
            ]
        if location_category:
            return super()._wms_sanitary_rejection_reasons(pallet, location)
        pallet_category = self._wms_resolve_sanitary_category(pallet)
        if not pallet_category:
            return [_('catégorie sanitaire inconnue')]
        if chamber_category.is_incompatible_with(pallet_category):
            return [
                _("catégorie sanitaire incompatible (%s)")
                % chamber_category.display_name
            ]
        return []
