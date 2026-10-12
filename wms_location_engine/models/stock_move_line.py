# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Réservation et capacité opposées au mouvement (décision du 11 octobre 2026).

Le moteur de proposition ne propose déjà pas la zone réservée à un autre
client ; un mouvement saisi à la main, un rangement ou une réception y
entraient pourtant. La réservation est donc vérifiée à ``_action_done``, par
où passent tous les chemins de validation. La capacité, elle, ne bloque pas :
le choix d'une destination pleine avertit seulement.
"""
from odoo import _, api, models
from odoo.exceptions import ValidationError


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    _WMS_RESERVATION_FIELDS = frozenset(
        {"location_dest_id", "owner_id", "package_id", "result_package_id", "quantity"}
    )

    @api.onchange("location_dest_id")
    def _onchange_wms_capacity_warning(self):
        if not self.location_dest_id or not self.product_id:
            return None
        warning = self.env["wms.location.engine"].wms_capacity_warning(
            self.location_dest_id,
            self.product_id,
            self.quantity_product_uom,
            package=self.result_package_id,
            pallet=self._wms_pallet(),
            exclude_ids=self._origin.ids,
        )
        return {"warning": warning} if warning else None

    def _action_done(self):
        self._wms_check_owner_reservation()
        return super()._action_done()

    @api.model_create_multi
    def create(self, vals_list):
        """Une ligne créée sur un mouvement fait met le stock à jour sans
        ``_action_done`` : la réservation y est vérifiée aussi."""
        lines = super().create(vals_list)
        lines.filtered(lambda line: line.state == "done")._wms_check_owner_reservation()
        return lines

    def write(self, vals):
        """Une ligne faite modifiée replace son stock sans ``_action_done`` :
        la réservation y est donc vérifiée de nouveau."""
        res = super().write(vals)
        if self._WMS_RESERVATION_FIELDS & vals.keys():
            self.filtered(lambda line: line.state == "done")._wms_check_owner_reservation()
        return res

    def _wms_pallet(self):
        """Palette déplacée : celle du colis source ; à défaut de colis source
        (réception), celle du colis d'arrivée."""
        self.ensure_one()
        Pallet = self.env["wms.pallet"].sudo()
        package = self.package_id or self.result_package_id
        if not package:
            return Pallet
        return Pallet.search([("package_id", "=", package.id)], limit=1)

    def _wms_check_owner_reservation(self):
        """Refuser l'entrée d'un emplacement réservé à un autre client.

        Le propriétaire est celui de la ligne, à défaut celui de la palette
        dont la ligne porte le colis ; il est comparé au réservataire sur le
        partenaire commercial, comme dans le moteur. Une ligne sans
        propriétaire n'entre dans aucun emplacement réservé.
        """
        Location = self.env["stock.location"].with_context(active_test=False)
        if not self or not Location.search_count(
            [("wms_reserved_owner_id", "!=", False)], limit=1
        ):
            return
        engine = self.env["wms.location.engine"]
        for line in self:
            if line.uom_id.compare(line.quantity, 0) <= 0:
                continue
            reserved = engine._wms_reservation_of(line.location_dest_id)
            if not reserved:
                continue
            pallet = line._wms_pallet()
            owner = line.owner_id or pallet.owner_id
            if (
                owner
                and owner.commercial_partner_id == reserved.commercial_partner_id
            ):
                continue
            raise ValidationError(line._wms_reservation_refusal(reserved, owner, pallet))

    def _wms_reservation_refusal(self, reserved, owner, pallet):
        self.ensure_one()
        values = {
            "location": self.location_dest_id.display_name,
            "client": reserved.sudo().display_name,
            "item": (pallet or self.product_id).sudo().display_name,
        }
        if owner:
            return _(
                "%(location)s is reserved for %(client)s: %(item)s, owned by "
                "%(owner)s, cannot be put there.",
                owner=owner.sudo().display_name,
                **values,
            )
        return _(
            "%(location)s is reserved for %(client)s: %(item)s has no owner "
            "and cannot be put there.",
            **values,
        )
