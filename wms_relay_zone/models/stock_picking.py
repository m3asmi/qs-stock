# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Le transfert de sortie de quarantaine reste lié à sa palette.

Le lien est posé par le serveur seul, suit le reliquat, et tient la
réservation comme la validation sur le colis de cette palette. C'est la seule
sortie de la zone pour une palette en quarantaine (décision du 11 octobre
2026) : un autre transfert ne la réserve pas et ne la valide pas.
"""

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

# Capacité serveur de poser le lien, qu'un contexte venu du RPC ne peut pas
# forger (même principe que la quarantaine de wms_pallet).
_LINK_CAPABILITY = object()
_LINK_CONTEXT_KEY = "_wms_quarantine_link_capability"
# Réservation d'un mouvement qui sort de la zone sans lien : les colis en
# quarantaine en sont écartés. La marque ne peut qu'écarter du stock.
_EXIT_CLOSED = object()
_EXIT_CLOSED_KEY = "_wms_quarantine_exit_closed"


def with_quarantine_link(records):
    return records.with_context(**{_LINK_CONTEXT_KEY: _LINK_CAPABILITY})


def _stock_in_quarantine_zone(pallet):
    """Le stock du colis de la palette encore dans une zone de quarantaine."""
    return pallet.package_id.quant_ids.filtered(
        lambda quant: quant.quantity and quant.location_id._wms_is_quarantine_area()
    )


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
        if "owner_id" in vals:
            for picking in self.filtered("wms_quarantine_pallet_id"):
                pallet = picking.wms_quarantine_pallet_id
                if picking.owner_id != pallet.owner_id:
                    raise UserError(
                        _(
                            "Transfer %(picking)s moves pallet %(pallet)s of "
                            "%(owner)s: its owner cannot be changed.",
                            picking=picking.name,
                            pallet=pallet.name,
                            owner=pallet.owner_id.display_name,
                        )
                    )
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

    def _action_done(self):
        res = super()._action_done()
        self._wms_lift_quarantine_after_return()
        return res

    def _wms_lift_quarantine_after_return(self):
        """Règle du 1er novembre 2026 : le retour fait, si rien de la palette
        ne reste en zone de quarantaine, la marque tombe. Un retour partiel,
        ou clos sans son reliquat, la laisse. Conséquence serveur de la
        validation : la marque n'est posée et ôtée que par lui. Limite admise
        par le pilote le 1er novembre 2026 : une palette ramenée ensuite dans
        la zone n'y porte pas de marque, que seule une réception pose."""
        for picking in self.filtered(
            lambda p: p.state == "done"
            and p.picking_type_code == "outgoing"
            and p.wms_quarantine_pallet_id.wms_quarantined
        ):
            pallet = picking.wms_quarantine_pallet_id.sudo()
            if _stock_in_quarantine_zone(pallet):
                continue
            pallet._wms_set_quarantined(False)
            pallet.message_post(
                body=_(
                    "Left quarantine: returned to its client by %(picking)s.",
                    picking=picking._get_html_link(),
                )
            )

    def _wms_quarantine_exit_pallet(self):
        """Palette que ce transfert, ou celui dont il est le reliquat, libère
        ou rend à son client."""
        picking = self
        seen = set()
        while picking and picking.id not in seen:
            seen.add(picking.id)
            if picking.wms_quarantine_pallet_id:
                return picking.wms_quarantine_pallet_id
            picking = picking.backorder_id
        return self.env["wms.pallet"]

    def _wms_is_legitimate_server_origin(self):
        """Un retour de quarantaine, ou son reliquat, est une sortie que le
        serveur crée pour sa palette, sans demande du client, tant qu'elle va
        au client propriétaire de la palette."""
        pallet = self._wms_quarantine_exit_pallet()
        if pallet:
            return (
                self.partner_id.commercial_partner_id
                == pallet.owner_id.commercial_partner_id
            )
        return super()._wms_is_legitimate_server_origin()


class StockMove(models.Model):
    _inherit = "stock.move"

    def _update_reserved_quantity_vals(
        self, need, location_id, lot_id=None, package_id=None, owner_id=None, strict=True
    ):
        """Un transfert de sortie de quarantaine ne réserve que le colis de sa
        palette, quel que soit le chemin de la réservation ; un autre mouvement
        qui sort de la zone n'y prend aucune palette en quarantaine."""
        move = self
        pallet = self.picking_id.wms_quarantine_pallet_id
        if pallet:
            if package_id and package_id != pallet.package_id:
                return [], 0
            package_id = pallet.package_id
        elif (
            location_id._wms_is_quarantine_area()
            and not self.location_dest_id._wms_is_quarantine_area()
        ):
            move = self.with_context(**{_EXIT_CLOSED_KEY: _EXIT_CLOSED})
        return super(StockMove, move)._update_reserved_quantity_vals(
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


class StockMoveLine(models.Model):
    _inherit = "stock.move.line"

    def _wms_check_quarantine_exit(self):
        """La palette ne quitte la zone que par sa libération ou son retour :
        le transfert de la ligne et celui de son mouvement sont liés à elle.
        Le lien est lu sur le transfert lui-même, jamais par ``backorder_id``
        que l'ORM laisse écrire : un reliquat de retour reçoit le lien du
        serveur (``_create_backorder_picking``). Un déplacement qui reste dans
        la zone de quarantaine passe."""
        super()._wms_check_quarantine_exit()
        destination = self.location_dest_id or self.move_id.location_dest_id
        if destination._wms_is_quarantine_area():
            return
        pickings = self.picking_id | self.move_id.picking_id
        if pickings and all(
            picking.wms_quarantine_pallet_id.package_id == self.package_id
            for picking in pickings
        ):
            return
        held = self.package_id.sudo().wms_pallet_id[:1]
        raise UserError(
            _(
                "Pallet %(pallet)s is in quarantine: it leaves the quarantine "
                "zone only by its release or its return to its client.",
                pallet=held.name or self.package_id.name,
            )
        )


class StockQuant(models.Model):
    _inherit = "stock.quant"

    def _get_gather_domain(
        self, product_id, location_id, lot_id=None, package_id=None, owner_id=None, strict=False
    ):
        domain = super()._get_gather_domain(
            product_id, location_id, lot_id, package_id, owner_id, strict
        )
        if self.env.context.get(_EXIT_CLOSED_KEY) is not _EXIT_CLOSED:
            return domain
        package_ids = self._wms_quarantined_package_ids()
        if not package_ids:
            return domain
        return domain & (
            Domain("package_id", "=", False)
            | Domain("package_id", "not in", list(package_ids))
        )
