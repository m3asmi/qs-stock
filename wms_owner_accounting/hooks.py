# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).


def post_init_hook(env):
    """Restreindre au client les réceptions et livraisons des entrepôts existants.

    Les entrepôts créés ensuite reçoivent la même valeur à leur création
    (``stock.warehouse._get_picking_type_create_values``). Une mise à jour du
    module ne rejoue pas ce hook : un choix de l'administrateur reste en place.
    """
    warehouses = env["stock.warehouse"].with_context(active_test=False).search([])
    warehouses._restrict_client_picking_types_to_owner()
