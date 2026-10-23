# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """La restriction au client ne vaut plus que pour les sociétés logistiques
    3PL (``res.company.wms_3pl``, cochées par wms_security avant ce module).

    Les réceptions et livraisons des entrepôts des autres sociétés, que
    l'installation avait restreintes, reprennent le comportement d'Odoo. Seule
    la valeur posée par ce module est rendue : un autre choix d'un
    administrateur reste en place.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    warehouses = (
        env["stock.warehouse"]
        .with_context(active_test=False)
        .search([("company_id.wms_3pl", "=", False)])
    )
    picking_types = env["stock.picking.type"]
    for type_field in warehouses._get_owner_restricted_picking_type_fields():
        picking_types |= warehouses.mapped(type_field)
    picking_types.filtered(
        lambda picking_type: picking_type.owner_restriction == "picking_partner"
    ).write({"owner_restriction": "standard_behavior"})
