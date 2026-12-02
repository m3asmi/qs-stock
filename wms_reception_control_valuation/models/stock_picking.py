# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
from odoo import _, api, models
from odoo.fields import Domain


class StockPicking(models.Model):
    """Le bouton « Palettes » d'une réception montre aussi les palettes de sa
    fiche de contrôle.

    Une palette ajoutée par l'opérateur sur la fiche n'est liée à la réception
    (``picking_id``) qu'à la validation. Le refus de validation pour valeur
    déclarée nulle renvoie pourtant à ce bouton : elle doit y être visible et
    comptée dès sa saisie, sans que le lien soit posé plus tôt (rejeu MKZ du
    8 novembre 2026, guide A.7).
    """

    _inherit = "stock.picking"

    def _wms_unlinked_control_pallets(self):
        """Les palettes des fiches de contrôle de ces réceptions qui ne sont
        liées à aucune réception. Une palette liée à une autre réception reste
        sous la sienne seulement."""
        return self.wms_reception_control_ids.line_ids.pallet_id.filtered(
            lambda pallet: not pallet.picking_id
        )

    @api.depends("wms_reception_control_ids.line_ids.pallet_id.picking_id")
    # pylint: disable-next=missing-return  # a compute returns nothing
    def _compute_wms_pallet_count(self):
        super()._compute_wms_pallet_count()
        for picking in self:
            picking.wms_pallet_count += len(picking._wms_unlinked_control_pallets())

    def action_view_wms_pallets(self):
        action = super().action_view_wms_pallets()
        pallets = self._wms_unlinked_control_pallets()
        if pallets:
            action["domain"] = list(
                Domain(action["domain"]) | Domain("id", "in", pallets.ids)
            )
        return action


class WmsReceptionControl(models.Model):
    _inherit = "wms.reception.control"

    @api.depends(
        "picking_id.wms_reception_ready_blocker",
        "picking_id.state",
        "line_ids.pallet_id.declared_value",
        "line_ids.pallet_id.state",
        "line_ids.pallet_id.picking_id",
    )
    @api.depends_context("lang")
    # pylint: disable-next=missing-return  # a compute returns nothing
    def _compute_pallet_value_blocker(self):
        super()._compute_pallet_value_blocker()
        for control in self:
            picking = control.picking_id
            if not picking or picking.state in ("done", "cancel"):
                continue
            if not picking._wms_requires_declared_value():
                continue
            missing = control.line_ids.pallet_id.filtered(
                lambda pallet: not pallet.picking_id
                and pallet.state != "cancelled"
                and pallet.declared_value <= 0
            )
            if missing:
                note = _(
                    "Valeur déclarée à renseigner sur les palettes ajoutées : %(pallets)s.",
                    pallets=", ".join(missing.mapped("name")),
                )
                control.pallet_value_blocker = "\n".join(
                    filter(None, (control.pallet_value_blocker, note))
                )
