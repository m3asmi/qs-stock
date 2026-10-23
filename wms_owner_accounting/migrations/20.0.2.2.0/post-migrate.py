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
    env["stock.warehouse"].with_context(active_test=False).search(
        [("company_id.wms_3pl", "=", False)]
    )._release_client_picking_types()
