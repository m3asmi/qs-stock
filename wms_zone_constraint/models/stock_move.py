# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
from odoo import _, api, models
from odoo.exceptions import ValidationError


class StockMove(models.Model):
    _inherit = "stock.move"

    def _wms_check_zone_pair(
        self, product, dest_location, pallet_ref=False, ignore_derogation=False
    ):
        """Shared pair-check: raises ValidationError when product and zone are incompatible.

        Domain vocabulary: this is the enforcement point for the Sanitary
        derogation (Dérogation sanitaire) on a Chambre/Emplacement, covering
        the Palette or product's ONSSA category against the Compatibility
        matrix; an active derogation marks the couple as an Affectation
        exceptionnelle.

        Returns early (no error) when the destination is not a zone, or when
        either category is missing/inactive. Uses the symmetric
        ``is_incompatible_with`` helper so a single-sided declaration blocks both
        directions without requiring double-entry.

        TASK-054: before raising, consults an active ``wms.zone.derogation``
        for the (pallet or product, location) couple. **In the absence of an
        active derogation this is byte-identical to the pre-TASK-054
        behaviour** (INV-014) — the lookup only ever *suppresses* the raise,
        it never changes the raised message or widens any other condition.

        ``pallet_ref`` is a ``"wms.pallet,<id>"`` reference string (or
        ``False``), resolved by the caller via ``_wms_resolve_pallet_ref``.
        This method never imports or depends on ``wms_pallet`` itself — see
        ``models/wms_zone_derogation.py`` for why.

        ``ignore_derogation=True`` skips the derogation lookup entirely: used
        by ``wms.zone.derogation.action_plan_corrective_transfer`` to verify
        the *chosen destination is genuinely compatible on its own merits* —
        an existing active derogation for the couple must never let a
        corrective transfer land back on the same still-incompatible
        chamber, which would close the derogation administratively without
        actually resolving the sanitary anomaly.
        """
        if not dest_location.is_zone:
            return
        zone_cat = dest_location.wms_zone_category_id
        if not zone_cat or not zone_cat.active:
            return
        product_cat = product.product_tmpl_id.wms_zone_category_id
        if not product_cat or not product_cat.active:
            return
        if not zone_cat.is_incompatible_with(product_cat):
            return
        if not ignore_derogation and self._wms_has_active_derogation(
            product, dest_location, pallet_ref=pallet_ref
        ):
            return
        raise ValidationError(
            _(
                "Cannot move product '%(product)s' (storage category: %(prod_cat)s) "
                "into zone '%(zone)s' (zone category: %(zone_cat)s). "
                "These storage categories are incompatible.",
                product=product.display_name,
                prod_cat=product_cat.name,
                zone=dest_location.display_name,
                zone_cat=zone_cat.name,
            )
        )

    def _wms_has_active_derogation(self, product, location, pallet_ref=False):
        """INV-017: a pallet-specific derogation only opens its own couple —
        it never falls back to a product-level match. A product-level
        derogation (no pallet involved, raw stock) matches on
        (product, location) only. The two granularities are deliberately
        kept separate so a pallet-scoped exception can never widen into a
        blanket permission for every future pallet of the same article.
        """
        Derogation = self.env["wms.zone.derogation"].sudo()
        domain = [("state", "=", "active"), ("location_id", "=", location.id)]
        if pallet_ref:
            return bool(
                Derogation.search_count(domain + [("pallet_ref", "=", str(pallet_ref))])
            )
        return bool(Derogation.search_count(domain + [("product_id", "=", product.id)]))

    def _wms_resolve_pallet_ref(self, line):
        """Best-effort: identify the ``wms.pallet`` a move line concerns via
        its package, without depending on ``wms_pallet`` (see
        ``models/wms_zone_derogation.py`` docstring). Returns
        ``"wms.pallet,<id>"`` or ``False`` — including when ``wms_pallet``
        simply isn't installed in this database (Test Requirement 7).
        """
        if "wms.pallet" not in self.env:
            return False
        package = line.result_package_id or line.package_id
        if not package:
            return False
        pallet = self.env["wms.pallet"].sudo().search(
            [("package_id", "=", package.id)], limit=1
        )
        return f"wms.pallet,{pallet.id}" if pallet else False

    @api.constrains("location_dest_id", "product_id")
    def _check_zone_category_compatibility(self):
        """Header-level constraint: fires on move create/write (fast first-line check).

        No pallet resolution here: at header-create time move lines/packages
        are typically not resolved yet, and the original module never
        attempted it either (single-sided fast check). Pallet-aware
        derogations are honoured at the move-line level below, where
        putaway has already resolved the real destination.
        """
        for move in self:
            move._wms_check_zone_pair(move.product_id, move.location_dest_id)

    def _action_assign(self):
        """Extend assign: validate putaway-resolved move-line destinations.

        Putaway rules rewrite ``stock.move.line.location_dest_id`` during assign.
        The header constraint on ``stock.move.location_dest_id`` never sees this
        resolved location, so we iterate move lines after super() and re-run the
        pair check against each line's actual landing zone.
        """
        res = super()._action_assign()
        for line in self.mapped("move_line_ids"):
            line.move_id._wms_check_zone_pair(
                line.product_id,
                line.location_dest_id,
                pallet_ref=line.move_id._wms_resolve_pallet_ref(line),
            )
        return res

    def _action_done(self, cancel_backorder=False):
        """Defensive pass at done time to catch any late destination rewrites."""
        res = super()._action_done(cancel_backorder=cancel_backorder)
        for line in self.mapped("move_line_ids"):
            line.move_id._wms_check_zone_pair(
                line.product_id,
                line.location_dest_id,
                pallet_ref=line.move_id._wms_resolve_pallet_ref(line),
            )
        return res
