# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le transfert de sortie de quarantaine reste lié à sa palette.

Le lien est posé par le serveur seul, suit le reliquat, et tient la
réservation comme la validation sur le colis de cette palette.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

# Capacité serveur de poser le lien, qu'un contexte venu du RPC ne peut pas
# forger (même principe que la quarantaine de wms_pallet).
_LINK_CAPABILITY = object()
_LINK_CONTEXT_KEY = "_wms_quarantine_link_capability"


def with_quarantine_link(records):
    return records.with_context(**{_LINK_CONTEXT_KEY: _LINK_CAPABILITY})


class StockPicking(models.Model):
    _inherit = "stock.picking"

    wms_quarantine_pallet_id = fields.Many2one(
        comodel_name="wms.pallet",
        string="Quarantined pallet",
        readonly=True,
        copy=False,
        index="btree_not_null",
        help="Pallet released from quarantine or returned to its client by "
        "this transfer.",
    )

    def _wms_check_quarantine_link_capability(self):
        if self.env.context.get(_LINK_CONTEXT_KEY) is not _LINK_CAPABILITY:
            raise AccessError(
                _(
                    "The quarantined pallet of a transfer is set by its "
                    "release or return, never by hand."
                )
            )

    @api.model_create_multi
    def create(self, vals_list):
        pickings = super().create(vals_list)
        # Lu après création : le lien peut venir d'un ``default_`` du contexte,
        # que le RPC peut aussi envoyer.
        if pickings.filtered("wms_quarantine_pallet_id"):
            pickings._wms_check_quarantine_link_capability()
        return pickings

    def write(self, vals):
        if "wms_quarantine_pallet_id" in vals:
            self._wms_check_quarantine_link_capability()
        result = super().write(vals)
        if "partner_id" in vals:
            for picking in self.filtered("wms_quarantine_pallet_id"):
                if not picking._wms_goes_to_pallet_owner():
                    raise UserError(
                        _(
                            "Transfer %(picking)s returns pallet %(pallet)s to "
                            "its client %(owner)s: it cannot go to another "
                            "client.",
                            picking=picking.name,
                            pallet=picking.wms_quarantine_pallet_id.name,
                            owner=picking.wms_quarantine_pallet_id.owner_id.display_name,
                        )
                    )
        return result

    def _wms_goes_to_pallet_owner(self):
        """Le destinataire est le client propriétaire de la palette, ou l'un
        de ses contacts."""
        self.ensure_one()
        owner = self.wms_quarantine_pallet_id.owner_id
        return (
            self.partner_id.commercial_partner_id == owner.commercial_partner_id
        )

    def _create_backorder_picking(self):
        """Le reliquat d'un retour reste ce retour : même palette."""
        backorder = super()._create_backorder_picking()
        if self.wms_quarantine_pallet_id:
            with_quarantine_link(backorder).write(
                {"wms_quarantine_pallet_id": self.wms_quarantine_pallet_id.id}
            )
        return backorder

    def _wms_is_legitimate_server_origin(self):
        """Un retour de quarantaine, ou son reliquat, est une sortie que le
        serveur crée pour sa palette, sans demande du client, tant qu'elle va
        au client propriétaire de la palette."""
        picking = self
        seen = set()
        while picking and picking.id not in seen:
            seen.add(picking.id)
            if picking.wms_quarantine_pallet_id:
                owner = picking.wms_quarantine_pallet_id.owner_id
                return (
                    self.partner_id.commercial_partner_id
                    == owner.commercial_partner_id
                )
            picking = picking.backorder_id
        return super()._wms_is_legitimate_server_origin()


class StockMove(models.Model):
    _inherit = "stock.move"

    def _update_reserved_quantity_vals(
        self, need, location_id, lot_id=None, package_id=None, owner_id=None, strict=True
    ):
        """Un transfert de sortie de quarantaine ne réserve que le colis de sa
        palette, quel que soit le chemin de la réservation."""
        pallet = self.picking_id.wms_quarantine_pallet_id
        if pallet:
            if package_id and package_id != pallet.package_id:
                return [], 0
            package_id = pallet.package_id
        return super()._update_reserved_quantity_vals(
            need, location_id, lot_id, package_id, owner_id, strict
        )

    def _action_done(self, cancel_backorder=False):
        for move in self.filtered("picking_id.wms_quarantine_pallet_id"):
            pallet = move.picking_id.wms_quarantine_pallet_id
            foreign = move.move_line_ids.filtered(
                lambda line, pallet=pallet: line.quantity
                and line.package_id != pallet.package_id
            )
            if foreign:
                raise UserError(
                    _(
                        "Transfer %(picking)s moves pallet %(pallet)s only: it "
                        "cannot take package %(package)s.",
                        picking=move.picking_id.name,
                        pallet=pallet.name,
                        package=", ".join(foreign.package_id.mapped("name"))
                        or _("without package"),
                    )
                )
        return super()._action_done(cancel_backorder=cancel_backorder)
