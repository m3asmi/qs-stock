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
        quants = super()._gather(
            product_id,
            location_id,
            lot_id=lot_id,
            package_id=package_id,
            owner_id=owner_id,
            strict=strict,
            qty=qty,
        )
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
