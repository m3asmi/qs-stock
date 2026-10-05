# Copyright 2026 Qamar Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
"""Jeu de catégories de zone neutre, pour les tests des modules qui en dépendent.

Un module métier ne cite pas, dans ses tests, les catégories d'un référentiel
réglementaire dont il ne dépend pas (``wms_onssa_ma``) : il crée les siennes et en
déclare l'incompatibilité par le mécanisme générique de ce module.

Le résultat est le même avec ou sans ``wms_onssa_ma`` installé. Sans parent ni
agrément, ces catégories sont toutes « non classées » pour lui ; la règle qui
isole une catégorie non classée d'une catégorie classée ne joue donc pas entre
elles, et seule la déclaration décide.
"""
from odoo.fields import Command


def create_zone_category(env, name, code, incompatible=None):
    """Crée une catégorie, incompatible avec ``incompatible`` s'il est donné."""
    return env["wms.zone.category"].create(
        {
            "name": name,
            "code": code,
            "incompatible_category_ids": [
                Command.set(incompatible.ids if incompatible else [])
            ],
        }
    )


def neutral_zone_categories(env):
    """Trois catégories deux à deux incompatibles : ``(froid, frais, isolée)``.

    « Isolée » ne reçoit aucun emplacement dans les tests qui l'utilisent :
    c'est la catégorie pour laquelle le moteur n'a aucun candidat.
    """
    frozen = create_zone_category(env, "Froid négatif (test)", "TEST_FROZEN")
    fresh = create_zone_category(env, "Frais (test)", "TEST_FRESH", frozen)
    isolated = create_zone_category(
        env, "Isolée (test)", "TEST_ISOLATED", frozen | fresh
    )
    return frozen, fresh, isolated
