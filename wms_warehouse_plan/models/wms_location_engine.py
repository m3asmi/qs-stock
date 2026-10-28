# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

from odoo import _, api, models
from odoo.exceptions import UserError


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
    def _wms_post_filter(self, pallet, candidates):
        """A level bin survives only as the bin the level scan would choose
        for the pallet's goods (decision of 15 October 2026)."""
        candidates = super()._wms_post_filter(pallet, candidates)
        choices = {}
        return candidates.filtered(
            lambda loc: not self._wms_level_rejection_reason(pallet, loc, choices)
        )

    @api.model
    def _wms_level_rejection_reason(self, pallet, location, choices=None):
        """Why the level rule refuses ``location`` for ``pallet``, or ``""``.

        ``choices`` caches each level's answer within one filtering pass.
        """
        Location = self.env["stock.location"]
        level_bins = Location._wms_level_of(location)
        if not level_bins:
            return ""
        key = (location.location_id.id, location.level)
        if choices is None or key not in choices:
            try:
                answer = Location._wms_level_choice(
                    level_bins,
                    pallet.owner_id,
                    pallet.product_id,
                    pallet.lot_id,
                    pallet=pallet,
                )
            except UserError as error:
                answer = error.args[0]
            if choices is not None:
                choices[key] = answer
        else:
            answer = choices[key]
        if answer == location:
            return ""
        if isinstance(answer, str):
            return answer
        return _(
            "le niveau %(level)s prend cette palette en %(position)s, la "
            "position la plus profonde accessible depuis l'allée",
            level=Location._wms_level_label(answer),
            position=answer.display_name,
        )

    @api.model
    def _wms_rejection_reasons(self, pallet, location):
        reasons = super()._wms_rejection_reasons(pallet, location)
        level_reason = self._wms_level_rejection_reason(pallet, location)
        if level_reason:
            reasons.append(level_reason)
        return reasons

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
