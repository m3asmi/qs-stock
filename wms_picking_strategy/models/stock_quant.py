# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""La réservation d'une sortie suit les propriétaires connus des quants.

Les propriétaires connus d'un quant sont son ``owner_id`` et celui de la
palette (``wms.pallet.owner_id``) de son colis, chacun s'il existe, comparés
par entité commerciale : les quants d'une palette peuvent n'avoir aucun
propriétaire. Le filtre OCA
(``force_restricted_owner_id``) ne lit que ``owner_id`` ; il écarterait la
palette d'un client dont les quants n'en ont pas, et laisserait passer celle
d'un autre client. ``_gather`` est le point commun de la disponibilité
(``_get_available_quantity``) et du choix des quants
(``_get_reserve_quantity``) : le filtre y vaut pour les deux, et seulement
sous le contexte que pose la réservation d'une sortie (``stock_move.py``).
"""

from odoo import models

# (propriétaire attendu, ou False pour le stock propre ; stock sans
# propriétaire effectif admis)
RESERVE_SCOPE_KEY = "wms_reserve_scope"
# Colis de la palette imposée d'un mouvement : la réservation n'y prend rien
# d'autre (``stock.move.wms_restrict_pallet_id``).
RESERVE_PACKAGE_KEY = "wms_reserve_package_id"


class StockQuant(models.Model):
    _inherit = "stock.quant"

    def _gather(
        self,
        product_id,
        location_id,
        lot_id=None,
        package_id=None,
        owner_id=None,
        strict=False,
        qty=0,
    ):
        # Le colis imposé entre dans le domaine de ``super()`` : le retrait
        # « moins de colis » y choisit ses colis selon ``qty`` ; un filtre posé
        # après pourrait écarter tout ce qu'il a retenu. La clé ne fait que
        # restreindre : un autre colis demandé, ou le stock hors colis
        # (``strict`` sans colis), ne donne rien.
        imposed_id = self.env.context.get(RESERVE_PACKAGE_KEY)
        if imposed_id:
            if (package_id and package_id.id != imposed_id) or (
                strict and not package_id
            ):
                return self.browse()
            package_id = self.env["stock.package"].browse(imposed_id)
        quants = super()._gather(
            product_id,
            location_id,
            lot_id=lot_id,
            package_id=package_id,
            owner_id=owner_id,
            strict=strict,
            qty=qty,
        )
        if imposed_id and lot_id:
            # Le domaine natif d'un lot admet aussi le stock sans lot, que
            # ``stock_restrict_lot`` marquerait du lot demandé : sur la palette
            # imposée, seul ce lot sert (lot et palette se combinent).
            quants = quants.filtered(lambda quant: quant.lot_id == lot_id)
        scope = self.env.context.get(RESERVE_SCOPE_KEY)
        if scope is None:
            return quants
        expected_owner_id, allow_unowned = scope
        owners = quants._wms_known_owner_ids()
        return quants.filtered(
            lambda quant: owners[quant.id] == {expected_owner_id}
            or (allow_unowned and not owners[quant.id])
        )

    def _wms_known_owner_ids(self):
        """``{quant.id: entités commerciales de ses propriétaires connus}``.

        Le propriétaire du quant et celui de la palette de son colis, chacun
        s'il existe. Un quant ne sert le client C que si cet ensemble vaut
        ``{C}`` : des propriétaires en conflit ne servent personne, et le
        stock propre ne prend qu'un quant sans aucun propriétaire.
        """
        pallet_owners = {
            pallet.package_id.id: pallet.owner_id.commercial_partner_id.id
            for pallet in self.package_id.sudo().wms_pallet_id
        }
        known = {}
        for quant in self:
            owners = set()
            if quant.owner_id:
                owners.add(quant.owner_id.commercial_partner_id.id)
            if quant.package_id.id in pallet_owners:
                owners.add(pallet_owners[quant.package_id.id])
            known[quant.id] = owners
        return known
