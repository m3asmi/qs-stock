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
        candidates = self._wms_level_prefilter(pallet, candidates)
        candidates = super()._wms_post_filter(pallet, candidates)
        choices = {}
        return candidates.filtered(
            lambda loc: not self._wms_level_rejection_reason(pallet, loc, choices)
        )

    @api.model
    def _wms_level_prefilter(self, pallet, candidates):
        """Drop, for the whole window at once, the level bins the level rule
        refuses for sure: not the deepest reachable free bin of their level,
        or in a level that stores other goods than the pallet's.

        The per-position capacity checks cost several queries each; without
        this pass a warehouse full of levels holding other lots was checked
        position by position before the rule refused it (load test of
        28 October 2026). The survivors still go through the full rule.
        """
        Location = self.env["stock.location"]
        level_candidates = candidates.filtered(
            lambda loc: loc.location_kind == "bin"
            and loc.level
            and loc.wms_depth_position > 0
        )
        if not level_candidates:
            return candidates
        # The bins ``_wms_level_of`` would read, for every level at once.
        siblings = Location.search(
            [
                ("location_id", "in", level_candidates.location_id.ids),
                ("level", "in", list(set(level_candidates.mapped("level")))),
                ("location_kind", "=", "bin"),
                ("wms_depth_position", ">", 0),
            ]
        )
        levels = {}
        for location in siblings:
            key = (location.location_id.id, location.level)
            levels[key] = levels.get(key, Location) | location
        # sudo: as ``_wms_level_contents``, the stock of every owner.
        quants = self.env["stock.quant"].sudo().search(
            [("location_id", "in", siblings.ids), ("quantity", ">", 0)]
        )
        goods = (pallet.owner_id, pallet.product_id, pallet.lot_id)
        foreign = {
            (quant.location_id.location_id.id, quant.location_id.level)
            for quant in quants
            if (quant.owner_id, quant.product_id, quant.lot_id) != goods
        }
        refused = Location
        for key, level_bins in levels.items():
            if key in foreign:
                refused |= level_bins
            else:
                chosen = Location._wms_reachable_free_bins(level_bins)[-1:]
                refused |= level_bins - chosen
        return candidates - (level_candidates & refused)

    @api.model
    def _wms_post_filter_empty_message(self, pallet, label):
        """Name the level rule when it refuses the remaining locations: the
        scan screen blamed the real capacity for levels that each held another
        lot (load test of 28 October 2026).

        The level rule alone: the level prefilter removes every candidate, or
        the capacity admits a prefilter survivor (the full level rule refused
        it). Both rules: the capacity refuses every survivor, and the level rule
        refused a whole level or a position the capacity admits (a free level
        keeps only its deepest position). Otherwise the capacity alone. Runs
        only when there is no proposal; each loop stops at the first position
        the capacity admits.
        """
        candidates = self.env["stock.location"].search(
            self._wms_hard_filter_domain(pallet)
        )
        survivors = self._wms_level_prefilter(pallet, candidates)
        level_message = _(
            "Aucun emplacement compatible %s : la règle d'un seul lot par "
            "niveau (un niveau ne prend qu'un lot, à la position libre la "
            "plus profonde accessible depuis l'allée) écarte tous les "
            "emplacements restants."
        ) % label
        if not survivors:
            return level_message
        # ``super()._wms_post_filter``: the post-filter without the level
        # rule, that is the real capacity.
        for location in survivors:
            if super()._wms_post_filter(pallet, location):
                return level_message

        def levels(locations):
            return {(loc.location_id.id, loc.level) for loc in locations if loc.level}

        level_refuses = bool(levels(candidates) - levels(survivors))
        if not level_refuses:
            for location in candidates - survivors:
                if super()._wms_post_filter(pallet, location):
                    level_refuses = True
                    break
        if not level_refuses:
            return super()._wms_post_filter_empty_message(pallet, label)
        return _(
            "Aucun emplacement compatible %s : la règle d'un seul lot par "
            "niveau et la capacité réelle (règle de produit de la catégorie "
            "de stockage, poids, quantité ou places par format de palette) "
            "écartent tous les emplacements restants."
        ) % label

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
        if isinstance(answer, str):
            return answer
        if answer == location:
            return ""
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
