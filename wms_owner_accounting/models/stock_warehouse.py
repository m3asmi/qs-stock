# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""Réceptions et livraisons d'un entrepôt réservées au stock du client.

Dans un 3PL, chaque réception et chaque livraison appartient à un client
propriétaire : leurs types d'opération portent ``owner_restriction =
picking_partner`` (stock_owner_restriction). La garde de réception
(``stock_picking.py``) refuse alors une ligne sans owner, et la réservation
native ne prend que le stock du propriétaire du transfert (``owner_id``, à
défaut ``partner_id``).

La valeur est posée à la création des types d'un entrepôt, et à l'installation
du module pour les entrepôts existants (``hooks.py``). La resynchronisation des
types d'un entrepôt modifié (``_get_picking_type_update_values``) n'y touche
pas : un choix fait à la main par un administrateur reste en place.
"""
from odoo import api, models


class StockWarehouse(models.Model):
    _inherit = "stock.warehouse"

    @api.model
    def _get_owner_restricted_picking_type_fields(self):
        """Types d'opération de l'entrepôt qui appartiennent à un client."""
        return ("in_type_id", "out_type_id")

    def _get_picking_type_create_values(self, max_sequence):
        values, max_sequence = super()._get_picking_type_create_values(max_sequence)
        # Seulement dans une société logistique 3PL (``res.company.wms_3pl``) :
        # ailleurs, réceptions et livraisons gardent le comportement d'Odoo.
        if self.company_id.wms_3pl:
            for type_field in self._get_owner_restricted_picking_type_fields():
                values[type_field]["owner_restriction"] = "picking_partner"
        return values, max_sequence

    def _restrict_client_picking_types_to_owner(self):
        picking_types = self.env["stock.picking.type"]
        for type_field in self._get_owner_restricted_picking_type_fields():
            picking_types |= self.filtered("company_id.wms_3pl").mapped(type_field)
        picking_types.write({"owner_restriction": "picking_partner"})

    def _release_client_picking_types(self):
        """Hors société 3PL, les types restreints par ce module reprennent le
        comportement d'Odoo ; un autre choix d'un administrateur reste."""
        picking_types = self.env["stock.picking.type"]
        for type_field in self._get_owner_restricted_picking_type_fields():
            picking_types |= self.mapped(type_field)
        picking_types.filtered(
            lambda picking_type: picking_type.owner_restriction == "picking_partner"
        ).write({"owner_restriction": "standard_behavior"})
