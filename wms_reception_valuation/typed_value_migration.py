# Copyright 2026 Qamar Soft
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl.html).
"""La valeur saisie des réceptions en cours (20.0.3.1.0, 8 octobre 2026).

La valeur écrite pour le camion est désormais gardée à part de la somme des
palettes : le reliquat d'une réception comptée court en part. À la mise à
jour, une réception ni faite ni annulée prend sa valeur déclarée actuelle comme
valeur saisie ; les autres restent telles quelles, et une valeur saisie déjà
posée n'est jamais remplacée.
"""


def migrate_typed_values(env):
    receptions = env["stock.picking"].search(
        [
            ("picking_type_code", "=", "incoming"),
            ("state", "not in", ("done", "cancel")),
            ("wms_valeur_saisie", "=", False),
        ]
    )
    for value, pickings in receptions.grouped("wms_valeur_declaree").items():
        pickings.wms_valeur_saisie = value
